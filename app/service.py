"""Task board domain logic.

Invariant maintained here: a task that is not DONE is waiting on dependencies
if and only if at least one of its `depends` is not DONE. Two statuses express
that, and clients never set either directly:

- WAITING: the task has not been started (it was TODO).
- PAUSED:  the task had been started (it was IN_PROGRESS); assignee is kept.

Both return to TODO once every dependency is DONE (a PAUSED task keeps its
assignee, and claim-next hands it back to that worker first). The rule is
re-applied whenever a task's dependencies change or a dependency enters/leaves
DONE. A DONE task is never touched (reopening a dependency does not invalidate
finished work).

Review stage: a task with a `reviewer` goes IN_PROGRESS -> REVIEW when completed
(instead of DONE). The reviewer role claims it via claim-next (it gets a lease
but stays REVIEW), then approves (-> DONE) or rejects (-> TODO with
`review_notes`). Like DONE, REVIEW is never touched by the waiting rule (the work
is finished), but it is not DONE for anyone that depends on it. A TODO task that
already has artifacts can be resubmitted (TODO -> REVIEW) without a worker run.
"""

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any

from app import config
from app.errors import ApiError
from app.models import (
    ClaimRequest, HeartbeatRequest, Priority, ProjectCreate, ProjectPatch, Status, StatusChange,
    TaskCreate, TaskPatch,
)

WAITING, TODO, IN_PROGRESS, REVIEW, PAUSED, DONE = (
    Status.WAITING, Status.TODO, Status.IN_PROGRESS, Status.REVIEW, Status.PAUSED, Status.DONE,
)
LEASED = (IN_PROGRESS, REVIEW)  # statuses in which a worker can hold a lease
AUTOMATIC = (WAITING, PAUSED)
STARTED = (IN_PROGRESS, PAUSED)  # statuses that require an assignee

# Manual transitions. Entering WAITING/PAUSED is automatic only; a `to: TODO`
# lands in WAITING instead when dependencies are unfinished.
ALLOWED_TRANSITIONS = {
    (TODO, IN_PROGRESS),   # start
    (IN_PROGRESS, DONE),   # complete
    (IN_PROGRESS, TODO),   # release (clears assignee)
    (PAUSED, TODO),        # release a paused task (clears assignee, -> WAITING)
    (DONE, TODO),          # reopen (assignee kept)
    (REVIEW, DONE),        # approve
    (REVIEW, TODO),        # reject: back to the assignee with review_notes
    (REVIEW, REVIEW),      # release a claimed review (drops the lease, stays queued)
    (TODO, REVIEW),        # resubmit existing work for review (needs reviewer + artifacts)
}
# `to: DONE` from IN_PROGRESS lands in REVIEW when the task has a reviewer.

JSON_FIELDS = ("input_files", "constraints", "acceptance_criteria", "artifacts")
TASK_FIELDS = (
    "project_id", "status", "priority", "assignee", "reviewer", "goal", "context", "input_files",
    "constraints", "depends", "acceptance_criteria", "artifacts",
)

PRIORITIES = list(Priority)
PRIORITY_RANK = {p.value: i for i, p in enumerate(PRIORITIES)}  # CRITICAL=0 ... LOW=3


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)  # single clock source; tests may patch it


def _fmt(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _now() -> str:
    return _fmt(_utcnow())


def _new_lease(seconds: int | None) -> dict[str, str]:
    expires = _utcnow() + timedelta(seconds=seconds or config.LEASE_DEFAULT_SECONDS)
    return {"lease_id": uuid.uuid4().hex, "lease_expires_at": _fmt(expires)}


def _placeholders(n: int) -> str:
    return ",".join("?" * n)


# ---------- read ----------

def _effective_priorities(conn: sqlite3.Connection) -> dict[str, tuple[int, str | None]]:
    """task id -> (effective priority rank, id of the task it was inherited from or None).

    A task not DONE inherits the highest priority of any unfinished task that
    waits on it, transitively. The graph is acyclic (enforced on write).
    """
    info = {
        r["id"]: (r["status"], PRIORITY_RANK[r["priority"]])
        for r in conn.execute("SELECT id, status, priority FROM tasks")
    }
    waiters: dict[str, list[str]] = {}
    for tid, dep in conn.execute(
        "SELECT td.task_id, td.depends_on FROM task_depends td "
        "JOIN tasks t ON t.id = td.task_id ORDER BY t.num"
    ):
        waiters.setdefault(dep, []).append(tid)

    memo: dict[str, tuple[int, str]] = {}

    def best(tid: str) -> tuple[int, str]:
        # Iterative post-order DFS over the waiter graph to avoid recursion limits.
        stack = [(tid, False)]
        while stack:
            cur, expanded = stack.pop()
            if cur in memo:
                continue
            live = [w for w in waiters.get(cur, []) if info[w][0] != DONE.value]
            if not expanded:
                stack.append((cur, True))
                stack.extend((w, False) for w in live if w not in memo)
                continue
            rank, src = info[cur][1], cur
            for w in live:
                w_rank, w_src = memo[w]
                if w_rank < rank:
                    rank, src = w_rank, w_src
            memo[cur] = (rank, src)
        return memo[tid]

    result: dict[str, tuple[int, str | None]] = {}
    for tid, (status, own) in info.items():
        if status == DONE.value:
            result[tid] = (own, None)
        else:
            rank, src = best(tid)
            result[tid] = (rank, None if src == tid else src)
    return result


def _hydrate(
    conn: sqlite3.Connection, rows: list[sqlite3.Row], with_effective: bool = True
) -> list[dict[str, Any]]:
    """Rows -> task dicts. Effective priority needs a whole-graph pass, so
    internal callers that only mutate state skip it (with_effective=False)."""
    if not rows:
        return []
    effective = _effective_priorities(conn) if with_effective else {}
    ids = [r["id"] for r in rows]
    ph = _placeholders(len(ids))
    depends: dict[str, list[str]] = {i: [] for i in ids}
    dependents: dict[str, list[str]] = {i: [] for i in ids}
    for tid, dep in conn.execute(
        f"SELECT task_id, depends_on FROM task_depends WHERE task_id IN ({ph}) "
        "ORDER BY task_id, position",
        ids,
    ):
        depends[tid].append(dep)
    for tid, dep in conn.execute(
        f"SELECT td.task_id, td.depends_on FROM task_depends td "
        f"JOIN tasks t ON t.id = td.task_id WHERE td.depends_on IN ({ph}) ORDER BY t.num",
        ids,
    ):
        dependents[dep].append(tid)

    tasks = []
    for row in rows:
        task = dict(row)
        task.pop("num")
        for f in JSON_FIELDS:
            task[f] = json.loads(task[f])
        task["depends"] = depends[task["id"]]
        task["dependents"] = dependents[task["id"]]
        if with_effective:
            rank, src = effective[task["id"]]
            task["effective_priority"] = PRIORITIES[rank].value
            task["effective_priority_from"] = src
        tasks.append(task)
    return tasks


def _load(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """Task for internal state changes (no effective priority)."""
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"task {task_id} not found")
    return _hydrate(conn, [row], with_effective=False)[0]


def get_task(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"task {task_id} not found")
    return _hydrate(conn, [row])[0]


def list_tasks(
    conn: sqlite3.Connection,
    status: Status | None = None,
    assignee: str | None = None,
    priority: Priority | None = None,
    reviewer: str | None = None,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    clauses, params = [], []
    if project_id is not None:
        clauses.append("project_id = ?")
        params.append(project_id)
    if reviewer is not None:
        clauses.append("reviewer = ?")
        params.append(reviewer)
    if status is not None:
        clauses.append("status = ?")
        params.append(status.value)
    if priority is not None:
        clauses.append("priority = ?")
        params.append(priority.value)
    if assignee is not None:
        clauses.append("assignee = ?")
        params.append(assignee)
    sql = "SELECT * FROM tasks"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY num"
    return _hydrate(conn, conn.execute(sql, params).fetchall())


def board(conn: sqlite3.Connection, project_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Columns by status; within a column, highest effective priority first, then oldest."""
    columns: dict[str, list[dict[str, Any]]] = {s.value: [] for s in Status}
    tasks = list_tasks(conn, project_id=project_id)
    for task in sorted(tasks, key=lambda t: PRIORITY_RANK[t["effective_priority"]]):
        columns[task["status"]].append(task)
    return columns


def _event_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    ev = dict(row)
    ev["changes"] = json.loads(ev["changes"])
    ev["meta"] = json.loads(ev["meta"]) if ev["meta"] else None
    return ev


def task_history(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)
    ).fetchall()
    if not rows:
        _load(conn, task_id)  # 404 if the task never existed
    return [_event_to_dict(r) for r in rows]


def list_events(
    conn: sqlite3.Connection, after: int = 0, task_id: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM task_events WHERE id > ?", [after]
    if task_id is not None:
        sql += " AND task_id = ?"
        params.append(task_id)
    sql += " ORDER BY id LIMIT ?"
    params.append(limit)
    return [_event_to_dict(r) for r in conn.execute(sql, params)]


# ---------- helpers ----------

def _check_version(task: dict[str, Any], expected: int | None) -> None:
    if expected is not None and expected != task["version"]:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            f"expected version {expected}, current version is {task['version']}",
            current_version=task["version"],
        )


def _pending_deps(conn: sqlite3.Connection, depends: list[str]) -> list[str]:
    if not depends:
        return []
    return [
        r[0]
        for r in conn.execute(
            f"SELECT id FROM tasks WHERE id IN ({_placeholders(len(depends))}) "
            "AND status != ? ORDER BY num",
            [*depends, DONE.value],
        )
    ]


def _validate_depends(conn: sqlite3.Connection, task_id: str | None, depends: list[str]) -> None:
    if task_id is not None and task_id in depends:
        raise ApiError(422, "INVALID_DEPENDS", "a task cannot depend on itself", field="depends")

    if depends:
        found = {
            r[0]
            for r in conn.execute(
                f"SELECT id FROM tasks WHERE id IN ({_placeholders(len(depends))})", depends
            )
        }
        missing = [d for d in depends if d not in found]
        if missing:
            raise ApiError(
                422,
                "UNKNOWN_DEPENDENCY",
                f"unknown tasks: {', '.join(missing)}",
                field="depends",
                missing=missing,
            )

    if task_id is None:
        return  # a brand-new task has no dependents, so it cannot close a cycle

    graph: dict[str, list[str]] = {}
    for src, dst in conn.execute(
        "SELECT task_id, depends_on FROM task_depends WHERE task_id != ?", (task_id,)
    ):
        graph.setdefault(src, []).append(dst)

    stack, seen = list(depends), set()
    while stack:
        cur = stack.pop()
        if cur == task_id:
            raise ApiError(
                409, "DEPENDENCY_CYCLE", "depends would create a dependency cycle", field="depends"
            )
        if cur not in seen:
            seen.add(cur)
            stack.extend(graph.get(cur, []))


def _validate_dependents(
    conn: sqlite3.Connection, depends: list[str], dependents: list[str]
) -> None:
    """Check `dependents` for a task being created with the given `depends`."""
    if not dependents:
        return

    found = {
        r["id"]: r["status"]
        for r in conn.execute(
            f"SELECT id, status FROM tasks WHERE id IN ({_placeholders(len(dependents))})",
            dependents,
        )
    }
    missing = [d for d in dependents if d not in found]
    if missing:
        raise ApiError(
            422, "UNKNOWN_DEPENDENT", f"unknown tasks: {', '.join(missing)}",
            field="dependents", missing=missing,
        )

    # The new task sits between `depends` (upstream) and `dependents` (downstream).
    # A cycle forms if any dependent is already upstream of the new task.
    graph: dict[str, list[str]] = {}
    for src, dst in conn.execute("SELECT task_id, depends_on FROM task_depends"):
        graph.setdefault(src, []).append(dst)
    upstream, stack = set(), list(depends)
    while stack:
        cur = stack.pop()
        if cur not in upstream:
            upstream.add(cur)
            stack.extend(graph.get(cur, []))
    looped = [d for d in dependents if d in upstream]
    if looped:
        raise ApiError(
            409, "DEPENDENCY_CYCLE",
            f"dependents would create a dependency cycle: {', '.join(looped)}",
            field="dependents",
        )

    done = [d for d in dependents if found[d] == DONE.value]
    if done:
        raise ApiError(
            409, "DEPENDENT_DONE",
            f"cannot add a dependency to DONE tasks: {', '.join(done)}; reopen them first",
            field="dependents", done=done,
        )

    in_review = [d for d in dependents if found[d] == REVIEW.value]
    if in_review:
        raise ApiError(
            409, "DEPENDENT_IN_REVIEW",
            f"cannot add a dependency to tasks in REVIEW: {', '.join(in_review)}; "
            "approve or reject them first",
            field="dependents", in_review=in_review,
        )

    full = [
        tid
        for tid, n in conn.execute(
            f"SELECT task_id, COUNT(*) FROM task_depends WHERE task_id IN "
            f"({_placeholders(len(dependents))}) GROUP BY task_id",
            dependents,
        )
        if n >= config.LIST_MAX_ITEMS
    ]
    if full:
        raise ApiError(
            422, "TOO_MANY_DEPENDS",
            f"tasks already have {config.LIST_MAX_ITEMS} depends: {', '.join(full)}",
            field="dependents",
        )


def _write_depends(conn: sqlite3.Connection, task_id: str, depends: list[str]) -> None:
    conn.execute("DELETE FROM task_depends WHERE task_id = ?", (task_id,))
    conn.executemany(
        "INSERT INTO task_depends (task_id, depends_on, position) VALUES (?, ?, ?)",
        [(task_id, dep, i) for i, dep in enumerate(depends)],
    )


def _record(
    conn: sqlite3.Connection,
    task_id: str,
    type_: str,
    actor: str | None,
    version: int,
    changes: dict[str, list[Any]],
    meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            task_id,
            type_,
            actor,
            version,
            json.dumps(changes, ensure_ascii=False),
            json.dumps(meta, ensure_ascii=False) if meta else None,
            _now(),
        ),
    )


def _update(
    conn: sqlite3.Connection,
    task: dict[str, Any],
    new_values: dict[str, Any],
    *,
    event: str,
    actor: str | None,
    meta: dict[str, Any] | None = None,
) -> dict[str, list[Any]]:
    """Apply changed fields, bump version, record one event. No-op if nothing changed.

    Any status write other than IN_PROGRESS drops the lease (including
    REVIEW -> REVIEW, a review release; a review claim sets only lease fields).
    Lease fields are kept out of the event's `changes`; a newly granted lease is
    noted in `meta` instead.
    """
    if "status" in new_values and new_values["status"] != IN_PROGRESS.value:
        new_values = {**new_values, "lease_id": None, "lease_expires_at": None}
    changes = {k: [task[k], v] for k, v in new_values.items() if task[k] != v}
    if not changes:
        return {}

    cols: dict[str, Any] = {}
    for field, (_, value) in changes.items():
        if field == "depends":
            _write_depends(conn, task["id"], value)
        elif field in JSON_FIELDS:
            cols[field] = json.dumps(value, ensure_ascii=False)
        else:
            cols[field] = value

    # Column names come from model field names, never from raw user input.
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(
        f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
        [*cols.values(), _now(), task["id"]],
    )
    recorded = {k: v for k, v in changes.items() if k not in ("lease_id", "lease_expires_at")}
    if changes.get("lease_id", [None, None])[1]:
        meta = {
            **(meta or {}),
            "lease_id": new_values["lease_id"],
            "lease_expires_at": new_values["lease_expires_at"],
        }
    _record(conn, task["id"], event, actor, task["version"] + 1, recorded, meta)
    return changes


def expire_leases(conn: sqlite3.Connection) -> int:
    """Reclaim tasks whose lease ran out: IN_PROGRESS returns to TODO (same
    assignee's queue); a claimed REVIEW stays REVIEW for another reviewer."""
    rows = conn.execute(
        f"SELECT * FROM tasks WHERE status IN ({_placeholders(len(LEASED))}) "
        "AND lease_expires_at <= ? ORDER BY num",
        (*[s.value for s in LEASED], _now()),
    ).fetchall()
    for task in _hydrate(conn, rows, with_effective=False):
        values: dict[str, Any] = {"lease_expired_count": task["lease_expired_count"] + 1}
        if task["status"] == IN_PROGRESS.value:
            values["status"] = TODO.value
        else:
            values.update(lease_id=None, lease_expires_at=None)
        _update(
            conn, task, values, event="lease_expired", actor="system",
            meta={"lease_id": task["lease_id"], "expired_at": task["lease_expires_at"]},
        )
    return len(rows)


def heartbeat(conn: sqlite3.Connection, task_id: str, req: HeartbeatRequest) -> dict[str, str]:
    """Extend the lease. No version bump or event, so heartbeats don't flood history."""
    task = _load(conn, task_id)
    if Status(task["status"]) not in LEASED or task["lease_id"] != req.lease_id:
        raise ApiError(
            409, "LEASE_LOST",
            "lease is no longer held; stop working on this task",
            status=task["status"],
        )
    expires = _new_lease(req.lease_seconds)["lease_expires_at"]
    conn.execute("UPDATE tasks SET lease_expires_at = ? WHERE id = ?", (expires, task_id))
    return {"task_id": task_id, "lease_id": req.lease_id, "lease_expires_at": expires}


def _sync_waiting(conn: sqlite3.Connection, task_id: str, actor: str | None, trigger: str) -> None:
    task = _load(conn, task_id)
    status = Status(task["status"])
    if status in (DONE, REVIEW):
        return
    pending = _pending_deps(conn, task["depends"])
    if pending:
        target = PAUSED if status in STARTED else WAITING
        if status is not target:
            _update(
                conn, task, {"status": target.value},
                event=target.value.lower(), actor=actor,
                meta={"trigger": trigger, "pending": pending},
            )
    elif status in AUTOMATIC:
        _update(
            conn, task, {"status": TODO.value},
            event="ready", actor=actor, meta={"trigger": trigger},
        )


def _sync_dependents(conn: sqlite3.Connection, task_id: str, actor: str | None) -> None:
    for (dependent,) in conn.execute(
        "SELECT task_id FROM task_depends WHERE depends_on = ?", (task_id,)
    ).fetchall():
        _sync_waiting(conn, dependent, actor, trigger=task_id)


def _migrate_blocked(conn: sqlite3.Connection) -> None:
    """Map the retired BLOCKED status: PAUSED if it was entered from IN_PROGRESS, else WAITING."""
    for (task_id,) in conn.execute("SELECT id FROM tasks WHERE status = 'BLOCKED'").fetchall():
        row = conn.execute(
            "SELECT changes FROM task_events WHERE task_id = ? "
            "AND json_extract(changes, '$.status[1]') = 'BLOCKED' ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        was = json.loads(row[0])["status"][0] if row else None
        new = PAUSED if was == IN_PROGRESS.value else WAITING
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (new.value, task_id))


def reconcile(conn: sqlite3.Connection) -> None:
    """Migrate legacy data and re-establish the waiting invariant (run at startup)."""
    _migrate_blocked(conn)
    # IN_PROGRESS rows from before leases existed get a fresh lease.
    for (task_id,) in conn.execute(
        "SELECT id FROM tasks WHERE status = ? AND lease_id IS NULL", (IN_PROGRESS.value,)
    ).fetchall():
        lease = _new_lease(None)
        conn.execute(
            "UPDATE tasks SET lease_id = ?, lease_expires_at = ? WHERE id = ?",
            (lease["lease_id"], lease["lease_expires_at"], task_id),
        )
    for (task_id,) in conn.execute(
        "SELECT id FROM tasks WHERE status != ? ORDER BY num", (DONE.value,)
    ).fetchall():
        _sync_waiting(conn, task_id, "system", trigger="startup")


# ---------- write ----------

def _resolve_project(conn: sqlite3.Connection, body: TaskCreate) -> str | None:
    """The new task's project: given, or inherited from `dependents` (a blocker or
    escalation belongs to the project of the task it unblocks)."""
    if body.project_id is not None:
        _require_project(conn, body.project_id)
        return body.project_id
    if not body.dependents:
        return None
    projects = {
        r[0] for r in conn.execute(
            f"SELECT project_id FROM tasks WHERE id IN ({_placeholders(len(body.dependents))})",
            body.dependents,
        )
    }
    if len(projects) > 1:
        raise ApiError(
            409, "CROSS_PROJECT_DEPENDENCY", "dependents belong to different projects; pass project_id",
            field="dependents",
        )
    return next(iter(projects), None)


def _check_same_project(
    conn: sqlite3.Connection, project_id: str | None, ids: list[str], field: str
) -> None:
    """Dependencies never cross projects: workers of one project can't see another's work."""
    if not ids:
        return
    other = [
        r[0] for r in conn.execute(
            f"SELECT id FROM tasks WHERE id IN ({_placeholders(len(ids))}) "
            "AND project_id IS NOT ? ORDER BY num",
            [*ids, project_id],
        )
    ]
    if other:
        raise ApiError(
            409, "CROSS_PROJECT_DEPENDENCY",
            f"tasks in another project: {', '.join(other)}", field=field, other=other,
        )


def create_task(conn: sqlite3.Connection, body: TaskCreate, actor: str | None) -> dict[str, Any]:
    _validate_depends(conn, None, body.depends)
    _validate_dependents(conn, body.depends, body.dependents)
    project_id = _resolve_project(conn, body)
    _check_same_project(conn, project_id, body.depends, "depends")
    _check_same_project(conn, project_id, body.dependents, "dependents")
    pending = _pending_deps(conn, body.depends)
    status = WAITING if pending else TODO

    num = conn.execute(
        "UPDATE counters SET value = value + 1 WHERE name = 'task' RETURNING value"
    ).fetchone()[0]
    task_id = f"TK-{num:04d}"
    ts = _now()
    conn.execute(
        """INSERT INTO tasks (id, num, project_id, status, priority, assignee, reviewer, goal,
                              context, input_files, constraints, acceptance_criteria, version,
                              created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
        (
            task_id,
            num,
            project_id,
            status.value,
            body.priority.value,
            body.assignee,
            body.reviewer,
            body.goal,
            body.context,
            json.dumps(body.input_files, ensure_ascii=False),
            json.dumps(body.constraints, ensure_ascii=False),
            json.dumps(body.acceptance_criteria, ensure_ascii=False),
            ts,
            ts,
        ),
    )
    _write_depends(conn, task_id, body.depends)
    task = _load(conn, task_id)
    changes = {f: [None, task[f]] for f in TASK_FIELDS}
    if body.dependents:
        changes["dependents"] = [None, body.dependents]
    _record(
        conn, task_id, "created", actor, 1, changes,
        {"pending": pending} if pending else None,
    )

    # Hook the new task in as a dependency of the requested tasks. They are
    # not DONE (validated), so each becomes WAITING or PAUSED.
    for dependent_id in body.dependents:
        dependent = _load(conn, dependent_id)
        _update(
            conn, dependent, {"depends": [*dependent["depends"], task_id]},
            event="updated", actor=actor, meta={"trigger": task_id},
        )
        _sync_waiting(conn, dependent_id, actor, trigger=task_id)
    return get_task(conn, task_id)


def update_task(
    conn: sqlite3.Connection, task_id: str, patch: TaskPatch, actor: str | None
) -> dict[str, Any]:
    task = _load(conn, task_id)
    _check_version(task, patch.expected_version)

    values = {}
    for f in patch.model_fields_set - {"expected_version"}:
        v = getattr(patch, f)
        values[f] = v.value if isinstance(v, Enum) else v

    if "depends" in values:
        _validate_depends(conn, task_id, values["depends"])
        _check_same_project(conn, task["project_id"], values["depends"], "depends")

    changes = _update(conn, task, values, event="updated", actor=actor)
    if "depends" in changes:
        _sync_waiting(conn, task_id, actor, trigger="depends_updated")
    return get_task(conn, task_id)


def change_status(
    conn: sqlite3.Connection, task_id: str, req: StatusChange, actor: str | None
) -> dict[str, Any]:
    task = _load(conn, task_id)
    _check_version(task, req.expected_version)
    if req.lease_id is not None and req.lease_id != task["lease_id"]:
        raise ApiError(
            409, "LEASE_LOST",
            "lease is no longer held; stop working on this task",
            status=task["status"],
        )

    src, dst = Status(task["status"]), req.to
    if dst in AUTOMATIC:
        raise ApiError(
            409, "INVALID_TRANSITION", f"{dst.value} is set automatically from dependency state"
        )
    pending = _pending_deps(conn, task["depends"])
    if src is WAITING or (src is PAUSED and dst is not TODO):
        raise ApiError(
            409, "DEPENDENCIES_NOT_DONE",
            f"task is {src.value}; dependencies not done: {', '.join(pending)}",
            pending=pending,
        )
    if (src, dst) not in ALLOWED_TRANSITIONS:
        raise ApiError(
            409, "INVALID_TRANSITION", f"cannot change status from {src.value} to {dst.value}"
        )

    # Resubmit: send already-done work back to review without a worker run, e.g.
    # after an escalation where the user sided with the work (then approve it).
    resubmitting = src is TODO and dst is REVIEW
    if resubmitting:
        if not task["reviewer"]:
            raise ApiError(409, "NO_REVIEWER", "task has no reviewer to resubmit to", field="reviewer")
        if not task["artifacts"]:
            raise ApiError(409, "NOTHING_TO_REVIEW", "task has no artifacts to review", field="artifacts")

    rejecting = src is REVIEW and dst is TODO
    if rejecting and req.review_notes is None:
        raise ApiError(
            422, "REVIEW_NOTES_REQUIRED", "rejecting a review needs review_notes",
            field="review_notes",
        )
    if not rejecting and req.review_notes is not None:
        raise ApiError(
            422, "REVIEW_NOTES_NOT_ALLOWED", "review_notes is only for rejecting (REVIEW -> TODO)",
            field="review_notes",
        )

    # Assignee is never cleared; a release returns the task to its worker's queue.
    assignee = req.assignee or task["assignee"]

    meta = None
    final = dst
    if src is IN_PROGRESS and dst is DONE and task["reviewer"]:
        final, meta = REVIEW, {"reviewer": task["reviewer"]}
    if dst is IN_PROGRESS:
        if not assignee:  # only possible for legacy rows created without an assignee
            raise ApiError(
                409, "ASSIGNEE_REQUIRED", "an assignee is required to start a task", field="assignee"
            )
        if pending:  # unreachable while the waiting invariant holds; kept as a guard
            raise ApiError(
                409, "DEPENDENCIES_NOT_DONE",
                f"dependencies not done: {', '.join(pending)}", pending=pending,
            )
    elif dst is TODO and pending:
        final, meta = WAITING, {"pending": pending}

    values: dict[str, Any] = {"status": final.value, "assignee": assignee}
    if final is IN_PROGRESS:
        values.update(_new_lease(req.lease_seconds))
    escalate = False
    if rejecting:
        rejections = task["review_rejected_count"] + 1
        values["review_notes"] = req.review_notes
        values["review_rejected_count"] = rejections
        limit = config.REVIEW_MAX_REJECTIONS
        escalate = limit > 0 and rejections % limit == 0
        if escalate:
            meta = {**(meta or {}), "escalated": True, "rejections": rejections}
    elif (src is REVIEW and final is DONE) or resubmitting:
        values["review_notes"] = ""  # resubmit overrides the last rejection (history keeps it)
    if resubmitting:
        meta = {"resubmitted": True, "reviewer": task["reviewer"]}
    if req.artifacts is not None:
        values["artifacts"] = req.artifacts
    _update(conn, task, values, event="status_changed", actor=actor, meta=meta)
    if (src is DONE) != (final is DONE):
        _sync_dependents(conn, task_id, actor)
    if escalate:
        _escalate_rejections(conn, _load(conn, task_id))
    return get_task(conn, task_id)


def _truncate_bytes(text: str, max_bytes: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."


def _escalate_rejections(conn: sqlite3.Connection, task: dict[str, Any]) -> None:
    """Circuit breaker: stop the work/review loop by adding a blocker that the
    rejected task waits for. Whoever handles it decides the fix (clarify the spec,
    split, reassign, or override the review), then completes it to resume the task.
    """
    n = task["review_rejected_count"]
    head = (
        f"{task['id']} ({task['assignee']}, reviewer {task['reviewer']}) was rejected {n} times. "
        "Decide: clarify spec/criteria, split, reassign, or approve over the review. "
        "Last notes: "
    )
    body = TaskCreate(
        goal=f"Resolve repeated review rejection of {task['id']}",
        assignee=config.ESCALATION_ASSIGNEE,
        context=_truncate_bytes(head + task["review_notes"], config.CONTEXT_MAX_BYTES),
        acceptance_criteria=[
            f"{task['id']} is changed so it can pass review (or approved/abandoned), "
            "and the reason is recorded in its context"
        ],
        dependents=[task["id"]],
    )
    create_task(conn, body, actor="system")


def claim_next(
    conn: sqlite3.Connection, req: ClaimRequest, actor: str | None
) -> dict[str, Any] | None:
    """Atomically pick the next task for `req.assignee` and lease it.

    Candidates: TODO tasks assigned to it (started -> IN_PROGRESS), and unclaimed
    REVIEW tasks whose reviewer it is (stay REVIEW, get a lease), all within
    `req.project_id` (no project: unscoped tasks only). Order: highest effective
    priority, then oldest. Must run inside a write (BEGIN IMMEDIATE) transaction.
    """
    if req.project_id is not None:
        _require_project(conn, req.project_id)
    rows = conn.execute(
        "SELECT * FROM tasks WHERE project_id IS ? AND ((status = ? AND assignee = ?) "
        "OR (status = ? AND reviewer = ? AND lease_id IS NULL)) ORDER BY num",
        (req.project_id, TODO.value, req.assignee, REVIEW.value, req.assignee),
    ).fetchall()
    if not rows:
        return None
    effective = _effective_priorities(conn)
    row = min(rows, key=lambda r: (effective[r["id"]][0], r["num"]))
    task = _hydrate(conn, [row], with_effective=False)[0]
    lease = _new_lease(req.lease_seconds)
    if task["status"] == REVIEW.value:
        _update(
            conn, task, lease, event="claimed", actor=actor or req.assignee,
            meta={"stage": "review"},
        )
    else:
        _update(
            conn, task, {"status": IN_PROGRESS.value, "assignee": req.assignee, **lease},
            event="claimed", actor=actor or req.assignee,
        )
    return get_task(conn, task["id"])


def delete_task(
    conn: sqlite3.Connection, task_id: str, expected_version: int | None, actor: str | None
) -> None:
    task = _load(conn, task_id)
    _check_version(task, expected_version)

    if task["dependents"]:
        raise ApiError(
            409,
            "TASK_HAS_DEPENDENTS",
            f"task is a dependency of: {', '.join(task['dependents'])}",
            dependents=task["dependents"],
        )
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    _record(
        conn, task_id, "deleted", actor, task["version"],
        {f: [task[f], None] for f in TASK_FIELDS},
    )


# ---------- projects ----------

PROJECT_JSON_FIELDS = ("setup", "conventions")


def _project_row(row: sqlite3.Row) -> dict[str, Any]:
    project = dict(row)
    for f in PROJECT_JSON_FIELDS:
        project[f] = json.loads(project[f])
    return project


def _require_project(conn: sqlite3.Connection, project_id: str) -> None:
    if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
        raise ApiError(
            422, "UNKNOWN_PROJECT", f"unknown project {project_id}", field="project_id",
        )


def get_project(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise ApiError(404, "PROJECT_NOT_FOUND", f"project {project_id} not found")
    return _project_row(row)


def list_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_project_row(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]


def create_project(conn: sqlite3.Connection, body: ProjectCreate) -> dict[str, Any]:
    if conn.execute("SELECT 1 FROM projects WHERE id = ?", (body.id,)).fetchone():
        raise ApiError(409, "PROJECT_EXISTS", f"project {body.id} already exists", field="id")
    ts = _now()
    conn.execute(
        """INSERT INTO projects (id, name, repo_path, default_branch, context, setup,
                                 test_command, conventions, version, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
        (
            body.id, body.name, body.repo_path, body.default_branch, body.context,
            json.dumps(body.setup, ensure_ascii=False), body.test_command,
            json.dumps(body.conventions, ensure_ascii=False), ts, ts,
        ),
    )
    return get_project(conn, body.id)


def update_project(conn: sqlite3.Connection, project_id: str, patch: ProjectPatch) -> dict[str, Any]:
    project = get_project(conn, project_id)
    _check_version(project, patch.expected_version)
    values = {
        f: getattr(patch, f) for f in patch.model_fields_set - {"expected_version"}
        if project[f] != getattr(patch, f)
    }
    if not values:
        return project
    cols = {
        f: json.dumps(v, ensure_ascii=False) if f in PROJECT_JSON_FIELDS else v
        for f, v in values.items()
    }
    # Column names come from model field names, never from raw user input.
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(
        f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", [*cols.values(), _now(), project_id]
    )
    return get_project(conn, project_id)


def delete_project(conn: sqlite3.Connection, project_id: str, expected_version: int | None) -> None:
    project = get_project(conn, project_id)
    _check_version(project, expected_version)
    n = conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id = ?", (project_id,)).fetchone()[0]
    if n:
        raise ApiError(
            409, "PROJECT_HAS_TASKS", f"project {project_id} still has {n} task(s)", tasks=n,
        )
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
