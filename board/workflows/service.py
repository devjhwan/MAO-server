"""Workflows: creating, reading, editing, transitions, exit criteria and the lead
session (docs/design/workflow-model.md 4, 5)."""

import json
import sqlite3
from datetime import datetime
from typing import Any

from board.auth.context import require_human
from board.core import clock, config
from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import check_version, dumps
from board.events.service import last_event_at, record
from board.projects.service import require_project
from board.tasks import queries as tasks
from board.workflows import requests, state
from board.workflows.models import (
    Claim, CriteriaPut, LeadIn, RepoMerged, RepoPatch, Review, Transition, WorkflowCreate, WorkflowPatch,
)


REVIEWER_TYPE = "reviewer"  # hooks label a subagent's tool calls `<agent_type>/<agent_id>`


def _allocate(conn: sqlite3.Connection, project_id: str) -> tuple[str, int]:
    key = conn.execute("SELECT key FROM projects WHERE id = ?", (project_id,)).fetchone()["key"]
    num = conn.execute("UPDATE counters SET value = value + 1 WHERE name = 'workflow' RETURNING value").fetchone()[0]
    n = conn.execute(
        "INSERT INTO counters (name, value) VALUES ('wf:' || ?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value", (key,),
    ).fetchone()[0]
    return f"{key}-W{n}", num


# ---------- reading ----------

def _criteria(conn: sqlite3.Connection, wf_id: str) -> list[dict[str, Any]]:
    discussing: set[int] = set()
    for req in requests.list_requests(conn, "open", wf_id):
        if req["kind"] == "criteria_change":
            discussing |= {c["num"] for c in req["payload"]["changes"] if c["num"] is not None}
    rows = conn.execute("SELECT * FROM criteria WHERE workflow_id = ? ORDER BY num", (wf_id,)).fetchall()
    return [{**dict(r), "discussing": r["num"] in discussing} for r in rows]


def _age(ts: str | None) -> float | None:
    if ts is None:
        return None
    return (clock.utcnow() - datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds()


def _entered_at(conn: sqlite3.Connection, wf_id: str, to: str) -> str | None:
    """When the workflow last moved into state `to` (its latest state_changed Event), or None."""
    return conn.execute(
        "SELECT MAX(at) FROM events WHERE workflow_id = ? AND subject = 'workflow' AND type = 'state_changed'"
        " AND json_extract(changes, '$.state[1]') = ?", (wf_id, to)).fetchone()[0]


def risks(conn: sqlite3.Connection, wf: dict[str, Any], criteria: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """System risk signals (4.5), computed on read."""
    out = []
    rejected = sum(c["rejected_count"] for c in criteria)
    if rejected:
        out.append({"code": "review_rejected", "count": rejected, "message": f"criteria reviews rejected {rejected} time(s)"})
    added = conn.execute("SELECT COUNT(*) FROM tasks WHERE workflow_id = ? AND planned = 0", (wf["id"],)).fetchone()[0]
    if added:
        out.append({"code": "tasks_added", "count": added, "message": f"{added} task(s) added after the plan started"})
    edited = conn.execute("SELECT COUNT(*) FROM tasks WHERE workflow_id = ? AND edited = 1", (wf["id"],)).fetchone()[0]
    if edited:
        out.append({"code": "tasks_edited", "count": edited, "message": f"{edited} task(s) changed after the plan started"})
    if wf["state"] in state.ACTIVE:
        age = _age(last_event_at(conn, wf["id"]))
        if age is not None and age > config.STALE_SECONDS:
            out.append({"code": "stale", "message": f"no activity for {int(age // 60)} min"})
    # Only while the lead should be working: in awaiting_human / awaiting_verification it waits for the
    # human, and its hooks heartbeat only on tool calls, so silence there is expected. Back in
    # in_progress, silence counts from the later of the last heartbeat and that return.
    if wf["state"] == "in_progress":
        beat = _age(wf["lead_heartbeat_at"])
        if beat is not None:
            since = _age(_entered_at(conn, wf["id"], "in_progress"))
            if since is not None:
                beat = min(beat, since)
        if beat is None or beat > config.LEAD_LOST_SECONDS:
            out.append({"code": "lead_lost", "message": "no lead heartbeat" if beat is None else f"lead silent for {int(beat)} s"})
    return out


def _summary(conn: sqlite3.Connection, wf: dict[str, Any]) -> dict[str, Any]:
    criteria = _criteria(conn, wf["id"])
    live = [c for c in criteria if c["state"] != "removed"]
    out = {
        **wf,
        "small": bool(wf["small"]),
        "legacy": bool(wf["legacy"]),
        "lead_risks": json.loads(wf["lead_risks"]),
        "depends": state.depends_of(conn, wf["id"]),
        "repos": [dict(r) for r in conn.execute(
            "SELECT repo, branch, base, worktree, merged_commit, merged_at FROM workflow_repos"
            " WHERE workflow_id = ? ORDER BY repo", (wf["id"],))],
        "criteria": criteria,
        "progress": {"met": sum(c["state"] == "met" for c in live), "total": len(live)},
        "task_counts": tasks.counts(conn, wf["id"]),
        "open_requests": requests.open_for(conn, wf["id"]),
        "risks": risks(conn, wf, criteria),
        "lead": {"session_id": wf["lead_session_id"], "hook_session_id": wf["lead_hook_session_id"],
                 "heartbeat_at": wf["lead_heartbeat_at"]},
    }
    return out


def get_workflow(conn: sqlite3.Connection, workflow_id: str) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    return {**_summary(conn, wf), "tasks": tasks.workflow_tasks(conn, wf["id"])}


def list_workflows(
    conn: sqlite3.Connection, project_id: str | None = None, state_: str | None = None, include_legacy: bool = False,
) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM workflows WHERE 1 = 1", []
    if project_id is not None:
        sql += " AND project_id = ?"
        params.append(project_id)
    if state_ is not None:
        sql += " AND state = ?"
        params.append(state_)
    if not include_legacy:
        sql += " AND legacy = 0"
    return [_summary(conn, dict(r)) for r in conn.execute(sql + " ORDER BY num", params)]


# ---------- writing ----------

def _check_depends(conn: sqlite3.Connection, wf_id: str | None, depends: list[str]) -> list[str]:
    ids = [state.resolve(d) for d in depends]
    if len(set(ids)) != len(ids):
        raise ApiError(422, "INVALID_DEPENDS", "duplicate workflow in depends", field="depends")
    for d in ids:
        if d == wf_id:
            raise ApiError(422, "INVALID_DEPENDS", "a workflow cannot depend on itself", field="depends")
        state.load(conn, d)
    if wf_id is not None:  # cycle: does any dependency (transitively) depend on wf_id?
        seen, stack = set(), list(ids)
        while stack:
            cur = stack.pop()
            if cur == wf_id:
                raise ApiError(422, "DEPENDENCY_CYCLE", f"{wf_id} would depend on itself", field="depends")
            if cur not in seen:
                seen.add(cur)
                stack.extend(state.depends_of(conn, cur))
    return ids


def _write_depends(conn: sqlite3.Connection, wf_id: str, ids: list[str]) -> None:
    conn.execute("DELETE FROM workflow_depends WHERE workflow_id = ?", (wf_id,))
    conn.executemany("INSERT INTO workflow_depends (workflow_id, depends_on) VALUES (?, ?)", [(wf_id, d) for d in ids])


def _write_criteria(conn: sqlite3.Connection, wf_id: str, texts: list[str]) -> None:
    conn.execute("DELETE FROM criteria WHERE workflow_id = ?", (wf_id,))
    ts = now()
    conn.executemany(
        "INSERT INTO criteria (workflow_id, num, text, state, version, updated_at) VALUES (?, ?, ?, 'unmet', 1, ?)",
        [(wf_id, i, t, ts) for i, t in enumerate(texts, 1)],
    )


def create_workflow(conn: sqlite3.Connection, body: WorkflowCreate, actor: str | None) -> dict[str, Any]:
    require_project(conn, body.project_id)
    known = {r[0] for r in conn.execute("SELECT name FROM project_repos WHERE project_id = ?", (body.project_id,))}
    names = [r.repo for r in body.repos]
    if len(set(names)) != len(names):
        raise ApiError(422, "INVALID_REPOS", "duplicate repo", field="repos")
    for name in names:
        if name not in known:
            raise ApiError(422, "UNKNOWN_REPO", f"project {body.project_id} has no repo {name}", field="repos")
    depends = _check_depends(conn, None, body.depends)
    wf_id, num = _allocate(conn, body.project_id)
    ts = now()
    conn.execute(
        "INSERT INTO workflows (id, num, project_id, title, goal, intent, interpretation, state, small, version,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, 1, ?, ?)",
        (wf_id, num, body.project_id, body.title, body.goal, body.intent, body.interpretation, int(body.small), ts, ts),
    )
    _write_depends(conn, wf_id, depends)
    conn.executemany("INSERT INTO workflow_repos (workflow_id, repo, branch, base) VALUES (?, ?, ?, ?)",
                     [(wf_id, r.repo, r.branch, r.base) for r in body.repos])
    _write_criteria(conn, wf_id, body.criteria)
    record(conn, "workflow", wf_id, "created", actor, project_id=body.project_id, workflow_id=wf_id, version=1,
           meta={"small": body.small, "criteria": len(body.criteria)})
    return get_workflow(conn, wf_id)


def update_workflow(conn: sqlite3.Connection, workflow_id: str, patch: WorkflowPatch, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    check_version(wf, patch.expected_version)
    fields = patch.model_fields_set - {"expected_version"}
    if wf["legacy"] or wf["state"] in state.TERMINAL:
        if fields - {"lead_risks"}:
            raise ApiError(409, "WORKFLOW_CLOSED", f"{wf['id']} is {wf['state']}: only lead_risks can change")
    if "small" in fields and patch.small != bool(wf["small"]) and wf["state"] != "draft":
        raise ApiError(409, "INVALID_STATE", "small can change only in draft", field="small")
    changes: dict[str, list[Any]] = {}
    cols: dict[str, Any] = {}
    for f in fields - {"depends"}:
        new = getattr(patch, f)
        old = json.loads(wf[f]) if f == "lead_risks" else (bool(wf[f]) if f == "small" else wf[f])
        if new != old:
            changes[f] = [old, new]
            cols[f] = dumps(new) if f == "lead_risks" else (int(new) if f == "small" else new)
    if "depends" in fields:
        old = state.depends_of(conn, wf["id"])
        new = _check_depends(conn, wf["id"], patch.depends)
        if sorted(new) != old:
            _write_depends(conn, wf["id"], new)
            changes["depends"] = [old, sorted(new)]
    if not changes:
        return get_workflow(conn, wf["id"])
    state.bump(conn, wf["id"], **cols)
    after = state.load(conn, wf["id"])
    record(conn, "workflow", wf["id"], "updated", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           version=after["version"], changes=changes)
    return get_workflow(conn, wf["id"])


def transition(conn: sqlite3.Connection, workflow_id: str, body: Transition, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    if wf["legacy"]:
        raise ApiError(409, "LEGACY_WORKFLOW", f"{wf['id']} holds migrated tasks and is read-only")
    a, cur = body.action, wf["state"]

    def need(*states: str) -> None:
        if cur not in states:
            raise ApiError(409, "INVALID_TRANSITION", f"{a} needs state {' or '.join(states)} (is {cur})",
                           state=cur, action=a)

    def need_reason() -> None:
        if not body.reason:
            raise ApiError(422, "REASON_REQUIRED", f"{a} needs a reason", field="reason")

    if a == "submit":
        need("draft")
        state.check_criteria_count(state.criteria_count(conn, wf["id"]))
        wf = state.set_state(conn, wf, "awaiting_approval", actor)
        requests.insert(conn, wf, "interpretation", True,
                        {"intent": wf["intent"], "interpretation": wf["interpretation"], "goal": wf["goal"],
                         "criteria": [c["text"] for c in _criteria(conn, wf["id"]) if c["state"] != "removed"]}, actor)
    elif a == "start":
        need("draft")
        if not wf["small"]:
            raise ApiError(409, "APPROVAL_REQUIRED", "only small workflows start without approval: use submit")
        state.check_criteria_count(state.criteria_count(conn, wf["id"]))
        state.check_can_activate(conn, wf)
        state.set_state(conn, wf, "in_progress", actor)
    elif a == "hold":
        need("draft", "awaiting_approval", "in_progress", "awaiting_human")
        need_reason()
        state.set_state(conn, wf, "on_hold", actor, held_from=cur, hold_reason=body.reason)
    elif a == "resume":
        need("on_hold")
        target = wf["held_from"] or "draft"
        if target in state.ACTIVE:
            state.check_can_activate(conn, wf)
        state.set_state(conn, wf, target, actor, held_from=None, hold_reason=None)
        state.sync_waiting(conn, wf["id"], actor)
    elif a == "submit_verification":
        need("in_progress")
        if not body.evidence:
            raise ApiError(422, "EVIDENCE_REQUIRED", "submit_verification needs the integration review in evidence", field="evidence")
        unmet = [c["num"] for c in _criteria(conn, wf["id"]) if c["state"] not in ("met", "removed")]
        if unmet:
            raise ApiError(409, "CRITERIA_NOT_MET", f"criteria not met: {unmet}", criteria=unmet)
        if state.criteria_count(conn, wf["id"]) == 0:
            raise ApiError(409, "CRITERIA_NOT_MET", "the workflow has no exit criteria")
        open_tasks = [r[0] for r in conn.execute(
            "SELECT id FROM tasks WHERE workflow_id = ? AND state IN ('waiting', 'in_progress', 'blocked') ORDER BY position",
            (wf["id"],))]
        if open_tasks:
            raise ApiError(409, "TASKS_OPEN", f"tasks not finished: {', '.join(open_tasks)}", tasks=open_tasks)
        if not body.reviewer:
            raise ApiError(422, "REVIEWER_REQUIRED", "submit_verification needs the integration reviewer's agent id",
                           field="reviewer")
        reviewer = _reviewer_id(body.reviewer)
        last_approval = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM events WHERE workflow_id = ? AND subject = 'criterion' AND type = 'approved'",
            (wf["id"],)).fetchone()[0]
        _require_reviewer_seen(conn, wf["id"], reviewer, last_approval, "the last criterion approval")
        wf = state.set_state(conn, wf, "awaiting_verification", actor, verify_requested_at=now())
        requests.insert(conn, wf, "verification", True, {"integration_review": body.evidence, "reviewer": reviewer},
                        actor)
    elif a == "abandon":
        need("draft", "awaiting_approval", "in_progress", "awaiting_human", "awaiting_verification", "on_hold")
        need_reason()
        require_human("abandoning a workflow")
        requests.withdraw_all(conn, wf["id"], actor)
        state.set_state(conn, wf, "abandoned", actor, abandon_reason=body.reason)
    return get_workflow(conn, wf["id"])


# ---------- exit criteria ----------

def put_criteria(conn: sqlite3.Connection, workflow_id: str, body: CriteriaPut, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    if wf["state"] not in ("draft", "awaiting_approval"):
        raise ApiError(409, "CRITERIA_LOCKED", "after the start, criteria change only through a criteria_change request")
    before = [c["text"] for c in _criteria(conn, wf["id"])]
    if before != body.criteria:
        _write_criteria(conn, wf["id"], body.criteria)
        state.bump(conn, wf["id"])
        record(conn, "workflow", wf["id"], "criteria_set", actor, project_id=wf["project_id"], workflow_id=wf["id"],
               changes={"criteria": [before, body.criteria]})
    return get_workflow(conn, wf["id"])


def _criterion(conn: sqlite3.Connection, wf_id: str, num: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM criteria WHERE workflow_id = ? AND num = ?", (wf_id, num)).fetchone()
    if row is None or row["state"] == "removed":
        raise ApiError(404, "CRITERION_NOT_FOUND", f"{wf_id} has no criterion {num}")
    return row


def _set_criterion(conn: sqlite3.Connection, wf: dict[str, Any], num: int, before: sqlite3.Row, type_: str,
                   actor: str | None, meta: dict[str, Any] | None = None, **cols: Any) -> None:
    sets = ", ".join(f"{c} = ?" for c in cols)
    conn.execute(f"UPDATE criteria SET {sets}, version = version + 1, updated_at = ? WHERE workflow_id = ? AND num = ?",
                 [*cols.values(), now(), wf["id"], num])
    state.bump(conn, wf["id"])
    record(conn, "criterion", f"{wf['id']}#{num}", type_, actor, project_id=wf["project_id"], workflow_id=wf["id"],
           changes={c: [before[c], v] for c, v in cols.items() if before[c] != v}, meta=meta)


def claim_criterion(conn: sqlite3.Connection, workflow_id: str, num: int, body: Claim, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    if wf["state"] != "in_progress":
        raise ApiError(409, "INVALID_STATE", f"criteria are claimed while in_progress (is {wf['state']})")
    row = _criterion(conn, wf["id"], num)
    if row["state"] != "unmet":
        raise ApiError(409, "INVALID_CRITERION_STATE", f"criterion {num} is {row['state']}")
    _set_criterion(conn, wf, num, row, "claimed", actor, state="in_review", evidence=body.evidence)
    return get_workflow(conn, wf["id"])


def _reviewer_id(raw: str) -> str:
    """The bare agent id (a `reviewer/` prefix, as hooks label it, is dropped)."""
    return raw[len(REVIEWER_TYPE) + 1:] if raw.startswith(REVIEWER_TYPE + "/") else raw


def _require_reviewer_seen(conn: sqlite3.Connection, wf_id: str, reviewer: str, after_event: int, since: str) -> None:
    """422 REVIEWER_NOT_SEEN unless the workflow's hooks recorded a tool event of the
    reviewer subagent `reviewer/<id>` after event `after_event`."""
    seen = conn.execute(
        "SELECT 1 FROM events WHERE workflow_id = ? AND subject = 'tool' AND id > ?"
        " AND json_extract(meta, '$.agent_id') = ? LIMIT 1",
        (wf_id, after_event, f"{REVIEWER_TYPE}/{reviewer}"),
    ).fetchone()
    if seen is None:
        raise ApiError(422, "REVIEWER_NOT_SEEN",
                       f"no tool call of subagent {REVIEWER_TYPE}/{reviewer} recorded for {wf_id} since {since}: "
                       "run a fresh reviewer subagent and pass the agent id the Agent tool returned",
                       field="reviewer", reviewer=reviewer)


def review_criterion(conn: sqlite3.Connection, workflow_id: str, num: int, body: Review, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    row = _criterion(conn, wf["id"], num)
    if row["state"] != "in_review":
        raise ApiError(409, "INVALID_CRITERION_STATE", f"criterion {num} is {row['state']}, not in_review")
    if body.verdict == "reject" and not body.notes:
        raise ApiError(422, "NOTES_REQUIRED", "a rejection needs notes", field="notes")
    reviewer = _reviewer_id(body.reviewer)
    claimed = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM events WHERE subject = 'criterion' AND subject_id = ? AND type = 'claimed'",
        (f"{wf['id']}#{num}",)).fetchone()[0]
    _require_reviewer_seen(conn, wf["id"], reviewer, claimed, f"criterion {num} was claimed")
    meta = {"reviewer": reviewer}
    if body.verdict == "approve":
        _set_criterion(conn, wf, num, row, "approved", actor, meta, state="met", review_notes=body.notes or "",
                       reviewed_by=reviewer)
    else:
        _set_criterion(conn, wf, num, row, "rejected", actor, meta, state="unmet", review_notes=body.notes,
                       rejected_count=row["rejected_count"] + 1, reviewed_by=reviewer)
    return get_workflow(conn, wf["id"])


# ---------- lead session ----------

def set_lead(conn: sqlite3.Connection, workflow_id: str, body: LeadIn, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    ts = now()
    state.bump(conn, wf["id"], lead_session_id=body.session_id, lead_hook_session_id=None, lead_heartbeat_at=ts)
    record(conn, "session", body.session_id, "lead_started", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           changes={"lead_session_id": [wf["lead_session_id"], body.session_id]})
    return get_workflow(conn, wf["id"])


def heartbeat(conn: sqlite3.Connection, workflow_id: str, body: LeadIn, actor: str | None = None) -> dict[str, Any]:
    """The lead is alive. `session_id` is the lead's app session (record_lead) or the
    Claude Code session its hooks report: the first heartbeat with an unknown id after
    a lead was recorded binds it as `lead_hook_session_id`."""
    wf = state.load(conn, workflow_id)
    sid = body.session_id
    ts = now()
    if wf["lead_session_id"] is None:
        raise ApiError(409, "LEAD_MISMATCH", f"{wf['id']} has no lead recorded", lead=None)
    if sid not in (wf["lead_session_id"], wf["lead_hook_session_id"]):
        if wf["lead_hook_session_id"] is not None:
            raise ApiError(409, "LEAD_MISMATCH",
                           f"{wf['id']}'s lead is {wf['lead_session_id']} (hooks {wf['lead_hook_session_id']})",
                           lead=wf["lead_session_id"], hook_session_id=wf["lead_hook_session_id"])
        conn.execute("UPDATE workflows SET lead_hook_session_id = ? WHERE id = ?", (sid, wf["id"]))
        record(conn, "session", sid, "hook_bound", actor, project_id=wf["project_id"], workflow_id=wf["id"],
               changes={"lead_hook_session_id": [None, sid]}, meta={"lead_session_id": wf["lead_session_id"]})
    conn.execute("UPDATE workflows SET lead_heartbeat_at = ? WHERE id = ?", (ts, wf["id"]))
    return {"session_id": sid, "heartbeat_at": ts}


# ---------- workflow repos: the lead's branches and the final merge ----------

def _workflow_repo(conn: sqlite3.Connection, wf: dict[str, Any], name: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM workflow_repos WHERE workflow_id = ? AND repo = ?", (wf["id"], name)).fetchone()
    if row is None:
        raise ApiError(404, "REPO_NOT_FOUND", f"{wf['id']} has no repo {name}: a repo is added only through a repo request")
    return row


def set_repo(conn: sqlite3.Connection, workflow_id: str, name: str, body: RepoPatch, actor: str | None) -> dict[str, Any]:
    """Record the branch, base (and worktree) the lead works on for a repo already on the workflow."""
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    row = _workflow_repo(conn, wf, name)
    new = {"branch": body.branch, "base": body.base}
    if body.worktree is not None:
        new["worktree"] = body.worktree
    changes = {c: [row[c], v] for c, v in new.items() if row[c] != v}
    if changes:
        sets = ", ".join(f"{c} = ?" for c in changes)
        conn.execute(f"UPDATE workflow_repos SET {sets} WHERE workflow_id = ? AND repo = ?",
                     [new[c] for c in changes] + [wf["id"], name])
        state.bump(conn, wf["id"])
        record(conn, "workflow", wf["id"], "repo_set", actor, project_id=wf["project_id"], workflow_id=wf["id"],
               changes=changes, meta={"repo": name})
    return get_workflow(conn, wf["id"])


def repo_merged(conn: sqlite3.Connection, workflow_id: str, name: str, body: RepoMerged, actor: str | None) -> dict[str, Any]:
    """The final merge of one repo's workflow branch into its base (after the human's verification)."""
    wf = state.load(conn, workflow_id)
    if wf["state"] != "done" or wf["legacy"]:
        raise ApiError(409, "NOT_DONE", f"{wf['id']} is {wf['state']}: merges are recorded only once it is done")
    row = _workflow_repo(conn, wf, name)
    ts = now()
    conn.execute("UPDATE workflow_repos SET merged_commit = ?, merged_at = ?, base = COALESCE(base, ?)"
                 " WHERE workflow_id = ? AND repo = ?", (body.commit, ts, body.base, wf["id"], name))
    state.bump(conn, wf["id"])
    record(conn, "workflow", wf["id"], "merged", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           changes={"merged_commit": [row["merged_commit"], body.commit]},
           meta={"repo": name, "commit": body.commit, "base": body.base, "branch": row["branch"]})
    return get_workflow(conn, wf["id"])
