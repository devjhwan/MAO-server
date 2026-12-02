"""Tasks: the lead's checklist inside a workflow (docs/design/workflow-model.md 7)."""

import sqlite3
from typing import Any

from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import check_version, dumps
from board.events.service import record
from board.tasks import queries
from board.tasks.ids import allocate, resolve
from board.tasks.models import TaskCreate, TaskPatch, TaskStateChange
from board.workflows import requests, state

CONTENT = ("title", "constraints", "inputs", "criteria")
TRANSITIONS = {
    "waiting": ("in_progress", "blocked", "cancelled"),
    "in_progress": ("done", "blocked", "cancelled", "waiting"),
    "blocked": ("waiting", "in_progress", "cancelled"),
    "done": (),
    "cancelled": (),
}


def _check_criteria(conn: sqlite3.Connection, wf_id: str, nums: list[int]) -> None:
    live = {r[0] for r in conn.execute("SELECT num FROM criteria WHERE workflow_id = ? AND state != 'removed'", (wf_id,))}
    missing = [n for n in nums if n not in live]
    if missing:
        raise ApiError(422, "UNKNOWN_CRITERION", f"{wf_id} has no criteria {missing}", field="criteria")


def _position(conn: sqlite3.Connection, wf_id: str, after: str | None, moving: str | None = None) -> float:
    rows = [r for r in conn.execute("SELECT id, position FROM tasks WHERE workflow_id = ? ORDER BY position, num", (wf_id,))
            if r["id"] != moving]
    if after is None:
        return rows[-1]["position"] + 1 if rows else 1.0
    if after.lower() == "first":
        return rows[0]["position"] - 1 if rows else 1.0
    target = resolve(conn, after)
    for i, r in enumerate(rows):
        if r["id"] == target:
            return (r["position"] + rows[i + 1]["position"]) / 2 if i + 1 < len(rows) else r["position"] + 1
    raise ApiError(422, "UNKNOWN_TASK", f"task {after} is not in {wf_id}", field="after")


def create_task(conn: sqlite3.Connection, workflow_id: str, body: TaskCreate, actor: str | None) -> dict[str, Any]:
    wf = state.load(conn, workflow_id)
    state.require_open(wf)
    _check_criteria(conn, wf["id"], body.criteria)
    planned = not queries.plan_started(conn, wf["id"])
    if not planned and not body.reason:
        raise ApiError(422, "REASON_REQUIRED", "a task added after the plan started needs a reason", field="reason")
    task_id, num = allocate(conn, wf["project_id"])
    ts = now()
    conn.execute(
        "INSERT INTO tasks (id, num, project_id, workflow_id, position, title, constraints, inputs, criteria, state,"
        " planned, change_reason, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?, 1, ?, ?)",
        (task_id, num, wf["project_id"], wf["id"], _position(conn, wf["id"], body.after), body.title,
         dumps(body.constraints), dumps(body.inputs), dumps(body.criteria), int(planned),
         None if planned else body.reason, ts, ts),
    )
    record(conn, "task", task_id, "created", actor, project_id=wf["project_id"], workflow_id=wf["id"], version=1,
           meta={"planned": planned, **({"reason": body.reason} if body.reason else {})})
    return queries.get_task(conn, task_id)


def _bump(conn: sqlite3.Connection, task_id: str, cols: dict[str, Any]) -> None:
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", [*cols.values(), now(), task_id])


def update_task(conn: sqlite3.Connection, task_id: str, patch: TaskPatch, actor: str | None) -> dict[str, Any]:
    task = queries.get_task(conn, task_id)
    check_version(task, patch.expected_version)
    wf = state.load(conn, task["workflow_id"])
    state.require_open(wf)
    fields = patch.model_fields_set - {"expected_version", "reason", "after"}
    changes = {f: [task[f], getattr(patch, f)] for f in fields if task[f] != getattr(patch, f)}
    moving = "after" in patch.model_fields_set
    if task["state"] in ("done", "cancelled") and (set(changes) - {"artifacts"} or moving):
        raise ApiError(409, "TASK_CLOSED", f"{task['id']} is {task['state']}: only artifacts can change")
    if "criteria" in changes:
        _check_criteria(conn, wf["id"], patch.criteria)
    cols: dict[str, Any] = {f: dumps(new) if f in queries.JSON_FIELDS else new for f, (_, new) in changes.items()}
    if moving:
        pos = _position(conn, wf["id"], patch.after, moving=task["id"])
        if pos != task["position"]:
            changes["position"] = [task["position"], pos]
            cols["position"] = pos
    if not changes:
        return task
    edit = bool(set(changes) & {*CONTENT, "position"})
    if edit and queries.plan_started(conn, wf["id"]):
        if not patch.reason:
            raise ApiError(422, "REASON_REQUIRED", "changing a task after the plan started needs a reason", field="reason")
        cols.update(edited=1, change_reason=patch.reason)
    _bump(conn, task["id"], cols)
    record(conn, "task", task["id"], "updated", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           version=task["version"] + 1, changes=changes, meta={"reason": patch.reason} if patch.reason else None)
    return queries.get_task(conn, task["id"])


def change_state(conn: sqlite3.Connection, task_id: str, body: TaskStateChange, actor: str | None) -> dict[str, Any]:
    task = queries.get_task(conn, task_id)
    wf = state.load(conn, task["workflow_id"])
    state.require_open(wf)
    cur, to = task["state"], body.to
    if to not in TRANSITIONS[cur]:
        raise ApiError(409, "INVALID_TRANSITION", f"task {task['id']} cannot go from {cur} to {to}", state=cur)
    cols: dict[str, Any] = {"state": to}
    if cur == "blocked":
        cols.update(blocked_reason=None, request_id=None)
    if to == "in_progress":
        if wf["state"] != "in_progress":
            raise ApiError(409, "WORKFLOW_NOT_RUNNING", f"{wf['id']} is {wf['state']}: tasks start while it is in_progress")
        other = conn.execute(
            "SELECT id FROM tasks WHERE workflow_id = ? AND state = 'in_progress' AND id != ?", (wf["id"], task["id"])
        ).fetchone()
        if other is not None:
            raise ApiError(409, "TASK_IN_PROGRESS", f"{other['id']} is in progress: tasks run one at a time", task=other["id"])
        if task["started_at"] is None:
            cols["started_at"] = now()
    elif to == "done":
        if not body.note:
            raise ApiError(422, "NOTE_REQUIRED", "finishing a task needs a note", field="note")
        cols.update(note=body.note, concern=int(body.concern), done_at=now())
    elif to == "blocked":
        if not body.reason:
            raise ApiError(422, "REASON_REQUIRED", "blocking a task needs a reason", field="reason")
        cols.update(blocked_reason=body.reason, request_id=body.request_id)
    elif to == "cancelled":
        if not body.reason:
            raise ApiError(422, "REASON_REQUIRED", "cancelling a task needs a reason", field="reason")
        cols["change_reason"] = body.reason
    if body.artifacts is not None:
        cols["artifacts"] = dumps(body.artifacts)
    req = None
    if to == "blocked" and body.request_id is not None:
        req = requests.load(conn, body.request_id)
        if req["workflow_id"] != wf["id"] or req["state"] != "open":
            raise ApiError(422, "INVALID_REQUEST", f"R-{body.request_id} is not an open request of {wf['id']}", field="request_id")
    _bump(conn, task["id"], cols)
    after = queries.get_task(conn, task["id"])
    changes = {c: [task[c], after[c]] for c in cols if c in after and task[c] != after[c]}
    record(conn, "task", task["id"], "state_changed", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           version=after["version"], changes=changes)
    if req is not None:
        requests.escalate(conn, req, actor)
    return after
