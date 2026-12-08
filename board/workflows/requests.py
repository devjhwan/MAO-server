"""Requests to the human: the inbox (docs/design/workflow-model.md 6)."""

import json
import sqlite3
from typing import Any

from board.auth.context import is_human, require_human
from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import dumps
from board.events.service import record
from board.projects.service import add_repo
from board.workflows import state
from board.workflows.models import RequestCreate, Resolve

DELEGABLE = ("question", "repo")  # the top session may resolve them with the human's words
HUMAN_ONLY = ("criteria_change", "verification")
WITHDRAWABLE = ("question", "repo", "criteria_change")
DECISIONS = {
    "question": ("answer",),
    "repo": ("approve", "reject"),
    "criteria_change": ("approve", "reject"),
    "verification": ("approve", "reject"),
}
RESOLVED_STATE = {"approve": "approved", "reject": "rejected", "answer": "answered", "withdraw": "withdrawn"}


def hydrate(row: sqlite3.Row, project_id: str) -> dict[str, Any]:
    req = dict(row)
    req["payload"] = json.loads(req["payload"])
    req["blocking"] = bool(req["blocking"])
    req["project_id"] = project_id
    return req


def load(conn: sqlite3.Connection, request_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT r.*, w.project_id AS project_id FROM requests r JOIN workflows w ON w.id = r.workflow_id WHERE r.id = ?",
        (request_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", f"request R-{request_id} not found")
    return hydrate(row, row["project_id"])


def list_requests(
    conn: sqlite3.Connection, state_: str | None = None, workflow_id: str | None = None, project_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT r.*, w.project_id AS project_id FROM requests r JOIN workflows w ON w.id = r.workflow_id WHERE 1 = 1"
    params: list[Any] = []
    for col, val in (("r.state", state_), ("r.workflow_id", workflow_id), ("w.project_id", project_id)):
        if val is not None:
            sql += f" AND {col} = ?"
            params.append(val)
    return [hydrate(r, r["project_id"]) for r in conn.execute(sql + " ORDER BY r.id", params)]


def open_for(conn: sqlite3.Connection, workflow_id: str) -> list[dict[str, Any]]:
    return list_requests(conn, "open", workflow_id)


def insert(conn: sqlite3.Connection, wf: dict[str, Any], kind: str, blocking: bool, payload: dict[str, Any],
           actor: str | None, task_id: str | None = None) -> dict[str, Any]:
    cur = conn.execute(
        "INSERT INTO requests (workflow_id, task_id, kind, blocking, state, payload, created_by, created_at)"
        " VALUES (?, ?, ?, ?, 'open', ?, ?, ?)",
        (wf["id"], task_id, kind, int(blocking), dumps(payload), actor, now()),
    )
    req = load(conn, cur.lastrowid)
    record(conn, "request", str(req["id"]), "opened", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           meta={"kind": kind, "blocking": blocking, "task_id": task_id})
    return req


def _live_criteria(conn: sqlite3.Connection, workflow_id: str) -> dict[int, sqlite3.Row]:
    return {r["num"]: r for r in conn.execute(
        "SELECT * FROM criteria WHERE workflow_id = ? AND state != 'removed'", (workflow_id,)
    )}


def create(conn: sqlite3.Connection, workflow_id: str, body: RequestCreate, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    task_id = None
    if body.task_id is not None:
        task_id = body.task_id.upper()
        if conn.execute("SELECT 1 FROM tasks WHERE id = ? AND workflow_id = ?", (task_id, wf["id"])).fetchone() is None:
            raise ApiError(422, "UNKNOWN_TASK", f"task {task_id} is not in {wf['id']}", field="task_id")
    if body.kind == "question":
        if not body.question:
            raise ApiError(422, "QUESTION_REQUIRED", "a question request needs `question`", field="question")
        payload: dict[str, Any] = {"question": body.question}
        blocking = body.blocking
    elif body.kind == "repo":
        if body.repo is None:
            raise ApiError(422, "REPO_REQUIRED", "a repo request needs `repo`", field="repo")
        if body.repo.name in state.repos_of(conn, wf["id"]):
            raise ApiError(409, "REPO_ALREADY_ADDED", f"{wf['id']} already has repo {body.repo.name}")
        known = conn.execute(
            "SELECT 1 FROM project_repos WHERE project_id = ? AND name = ?", (wf["project_id"], body.repo.name)
        ).fetchone() is not None
        if not known and body.repo.path is None:
            raise ApiError(422, "REPO_PATH_REQUIRED", f"repo {body.repo.name} is new to the project: give its path", field="repo.path")
        payload = {"repo": body.repo.model_dump(exclude_none=True), "new_to_project": not known}
        blocking = False
    else:  # criteria_change
        if wf["state"] not in ("in_progress", "awaiting_human"):
            raise ApiError(409, "INVALID_STATE", "criteria changes are for started workflows; edit them directly before")
        if not body.changes:
            raise ApiError(422, "CHANGES_REQUIRED", "a criteria_change request needs `changes`", field="changes")
        live = _live_criteria(conn, wf["id"])
        for c in body.changes:
            if c.num is None and c.text is None:
                raise ApiError(422, "INVALID_CHANGE", "a change needs num, text or both", field="changes")
            if c.num is not None and c.num not in live:
                raise ApiError(422, "UNKNOWN_CRITERION", f"criterion {c.num} does not exist", field="changes")
        payload = {"changes": [c.model_dump() for c in body.changes], "reason": body.reason,
                   "before": {n: r["text"] for n, r in live.items()}}
        blocking = True
    req = insert(conn, wf, body.kind, blocking, payload, actor, task_id)
    state.sync_waiting(conn, wf["id"], actor)
    return req


def escalate(conn: sqlite3.Connection, req: dict[str, Any], actor: str | None) -> None:
    """A task now waits for this open request: it blocks the workflow from here on."""
    if req["blocking"]:
        return
    conn.execute("UPDATE requests SET blocking = 1 WHERE id = ?", (req["id"],))
    record(conn, "request", str(req["id"]), "escalated", actor, project_id=req["project_id"],
           workflow_id=req["workflow_id"], changes={"blocking": [False, True]})
    state.sync_waiting(conn, req["workflow_id"], actor)


def _apply_criteria_changes(conn: sqlite3.Connection, wf: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    ts = now()
    next_num = conn.execute("SELECT COALESCE(MAX(num), 0) + 1 FROM criteria WHERE workflow_id = ?", (wf["id"],)).fetchone()[0]
    for c in changes:
        if c["num"] is None:
            conn.execute(
                "INSERT INTO criteria (workflow_id, num, text, state, version, updated_at) VALUES (?, ?, ?, 'unmet', 1, ?)",
                (wf["id"], next_num, c["text"], ts),
            )
            next_num += 1
        elif c["text"] is None:
            conn.execute("UPDATE criteria SET state = 'removed', version = version + 1, updated_at = ?"
                         " WHERE workflow_id = ? AND num = ?", (ts, wf["id"], c["num"]))
        else:
            conn.execute(
                "UPDATE criteria SET text = ?, state = 'unmet', evidence = '', version = version + 1, updated_at = ?"
                " WHERE workflow_id = ? AND num = ?", (c["text"], ts, wf["id"], c["num"]),
            )
    state.check_criteria_count(state.criteria_count(conn, wf["id"]))
    state.bump(conn, wf["id"])


def _approve(conn: sqlite3.Connection, wf: dict[str, Any], req: dict[str, Any], actor: str | None) -> None:
    kind = req["kind"]
    if kind == "repo":
        repo = req["payload"]["repo"]
        if wf["state"] in state.ACTIVE:
            state.check_capacity(conn, wf, [repo["name"]])
        if conn.execute("SELECT 1 FROM project_repos WHERE project_id = ? AND name = ?",
                        (wf["project_id"], repo["name"])).fetchone() is None:
            add_repo(conn, wf["project_id"], repo)
        conn.execute("INSERT OR IGNORE INTO workflow_repos (workflow_id, repo) VALUES (?, ?)", (wf["id"], repo["name"]))
        state.bump(conn, wf["id"])
    elif kind == "criteria_change":
        _apply_criteria_changes(conn, wf, req["payload"]["changes"])
    elif kind == "verification":
        state.set_state(conn, wf, "done", actor, meta={"by_request": req["id"]})


def _reject(conn: sqlite3.Connection, wf: dict[str, Any], req: dict[str, Any], actor: str | None) -> None:
    if req["kind"] == "verification":
        state.set_state(conn, wf, "in_progress", actor, meta={"by_request": req["id"]})


def resolve(conn: sqlite3.Connection, request_id: int, body: Resolve, actor: str | None) -> dict[str, Any]:
    req = load(conn, request_id)
    if req["state"] != "open":
        raise ApiError(409, "REQUEST_CLOSED", f"request R-{request_id} is {req['state']}")
    kind, decision = req["kind"], body.decision
    wf = state.load(conn, req["workflow_id"])
    if decision == "withdraw":
        if kind not in WITHDRAWABLE:
            raise ApiError(422, "INVALID_DECISION", f"{kind} requests cannot be withdrawn")
    else:
        if decision not in DECISIONS[kind]:
            raise ApiError(422, "INVALID_DECISION", f"{kind} requests take {' or '.join(DECISIONS[kind])}", field="decision")
        if kind in HUMAN_ONLY:
            require_human(f"resolving a {kind} request")
        elif is_human() is not True and not body.verbatim:
            raise ApiError(422, "VERBATIM_REQUIRED", "resolving for the human needs their words in `verbatim`", field="verbatim")
        if decision == "answer" and not body.answer:
            raise ApiError(422, "ANSWER_REQUIRED", "an answer needs `answer`", field="answer")
        if decision == "reject" and kind == "verification" and not body.answer:
            raise ApiError(422, "ANSWER_REQUIRED", "say why in `answer` so the work can be fixed", field="answer")
        if decision == "approve":
            _approve(conn, wf, req, actor)
        elif decision == "reject":
            _reject(conn, wf, req, actor)
    conn.execute(
        "UPDATE requests SET state = ?, answer = ?, verbatim = ?, resolved_by = ?, resolved_at = ? WHERE id = ?",
        (RESOLVED_STATE[decision], body.answer, body.verbatim, actor, now(), request_id),
    )
    record(conn, "request", str(request_id), "resolved", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           changes={"state": ["open", RESOLVED_STATE[decision]]}, meta={"kind": kind})
    state.sync_waiting(conn, wf["id"], actor)
    return load(conn, request_id)


def withdraw_all(conn: sqlite3.Connection, workflow_id: str, actor: str | None) -> None:
    """Close every open request of an abandoned workflow."""
    for req in open_for(conn, workflow_id):
        conn.execute("UPDATE requests SET state = 'withdrawn', resolved_by = ?, resolved_at = ? WHERE id = ?",
                     (actor, now(), req["id"]))
        record(conn, "request", str(req["id"]), "resolved", actor, project_id=req["project_id"],
               workflow_id=workflow_id, changes={"state": ["open", "withdrawn"]}, meta={"kind": req["kind"], "abandoned": True})


def retire_start_approval(conn: sqlite3.Connection) -> None:
    """Startup cleanup for DBs from before workflows started without approval: `awaiting_approval`
    (also as `held_from`) becomes `draft`, open `interpretation` requests are withdrawn. Idempotent."""
    actor, meta = "system", {"start_approval_removed": True}
    for row in conn.execute("SELECT * FROM workflows WHERE state = 'awaiting_approval'").fetchall():
        state.set_state(conn, dict(row), "draft", actor, meta=meta)
    for row in conn.execute("SELECT * FROM workflows WHERE held_from = 'awaiting_approval'").fetchall():
        state.bump(conn, row["id"], held_from="draft")
        record(conn, "workflow", row["id"], "updated", actor, project_id=row["project_id"], workflow_id=row["id"],
               version=row["version"] + 1, changes={"held_from": ["awaiting_approval", "draft"]}, meta=meta)
    for req in list_requests(conn, "open"):
        if req["kind"] != "interpretation":
            continue
        conn.execute("UPDATE requests SET state = 'withdrawn', resolved_by = ?, resolved_at = ? WHERE id = ?",
                     (actor, now(), req["id"]))
        record(conn, "request", str(req["id"]), "resolved", actor, project_id=req["project_id"],
               workflow_id=req["workflow_id"], changes={"state": ["open", "withdrawn"]},
               meta={"kind": req["kind"], **meta})
