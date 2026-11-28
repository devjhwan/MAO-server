"""Writing task rows, dependency validation and the waiting invariant.

Statuses are read by kind (board/statuses/, `StatusSet`). Invariant: a task whose
status is not of kind `done` (or `review`) is waiting on dependencies iff at least
one of its `depends` is not of kind `done`. The `waiting` status (never started)
and the `paused` status (was started; assignee kept) express that; clients never
set either directly. Both return to the default `ready` status once every
dependency is done. Tasks of kind `done` and `review` are never touched (the work
is finished), but `review` does not satisfy dependents.
"""

import sqlite3
from typing import Any

from board.core import config
from board.core.errors import ApiError
from board.core.helpers import dumps, ph, set_columns
from board.tasks.events import record
from board.statuses.models import Kind
from board.statuses.service import StatusSet
from board.tasks.models import JSON_FIELDS
from board.tasks.queries import load


def write_depends(conn: sqlite3.Connection, task_id: str, depends: list[str]) -> None:
    conn.execute("DELETE FROM task_depends WHERE task_id = ?", (task_id,))
    conn.executemany(
        "INSERT INTO task_depends (task_id, depends_on, position) VALUES (?, ?, ?)",
        [(task_id, dep, i) for i, dep in enumerate(depends)],
    )


def update(
    conn: sqlite3.Connection, task: dict[str, Any], new_values: dict[str, Any], *,
    event: str, actor: str | None, meta: dict[str, Any] | None = None,
) -> dict[str, list[Any]]:
    """Apply changed fields, bump version, record one event. No-op if nothing changed.

    Any write of a status not of kind `active` drops the lease (including a review
    release, review -> review; a review claim sets only lease fields). Lease fields
    stay out of the event's `changes`; a newly granted lease goes into `meta`.
    """
    if "status" in new_values and StatusSet.load(conn).kind(new_values["status"]) is not Kind.ACTIVE:
        new_values = {**new_values, "lease_id": None, "lease_expires_at": None}
    changes = {k: [task[k], v] for k, v in new_values.items() if task[k] != v}
    if not changes:
        return {}
    cols = {}
    for field, (_, value) in changes.items():
        if field == "depends":
            write_depends(conn, task["id"], value)
        else:
            cols[field] = dumps(value) if field in JSON_FIELDS else value
    set_columns(conn, "tasks", task["id"], cols)
    recorded = {k: v for k, v in changes.items() if k not in ("lease_id", "lease_expires_at")}
    if changes.get("lease_id", [None, None])[1]:
        meta = {**(meta or {}), "lease_id": new_values["lease_id"], "lease_expires_at": new_values["lease_expires_at"]}
    record(conn, task["id"], event, actor, task["version"] + 1, recorded, meta)
    return changes


# ---------- dependency checks ----------

def _not_done(conn: sqlite3.Connection) -> tuple[str, list[str]]:
    """SQL condition (and its params) for a task status not of kind `done`."""
    done = StatusSet.load(conn).ids(Kind.DONE)
    return f"status NOT IN ({ph(len(done))})", done


def pending_deps(conn: sqlite3.Connection, depends: list[str]) -> list[str]:
    """Dependencies not yet of kind `done`."""
    if not depends:
        return []
    cond, params = _not_done(conn)
    return [r[0] for r in conn.execute(
        f"SELECT id FROM tasks WHERE id IN ({ph(len(depends))}) AND {cond} ORDER BY num",
        [*depends, *params],
    )]


def _statuses(conn: sqlite3.Connection, ids: list[str], code: str, field: str) -> dict[str, str]:
    """id -> status for `ids`; 422 `code` if any is unknown."""
    found = {r[0]: r[1] for r in conn.execute(f"SELECT id, status FROM tasks WHERE id IN ({ph(len(ids))})", ids)}
    missing = [i for i in ids if i not in found]
    if missing:
        raise ApiError(422, code, f"unknown tasks: {', '.join(missing)}", field=field, missing=missing)
    return found


def _upstream(conn: sqlite3.Connection, start: list[str], skip: str | None = None) -> set[str]:
    """Every task reachable from `start` through `depends` (ignoring `skip`'s own edges)."""
    graph: dict[str, list[str]] = {}
    for src, dst in conn.execute("SELECT task_id, depends_on FROM task_depends"):
        if src != skip:
            graph.setdefault(src, []).append(dst)
    seen, stack = set(), list(start)
    while stack:
        cur = stack.pop()
        if cur not in seen:
            seen.add(cur)
            stack.extend(graph.get(cur, []))
    return seen


def validate_depends(conn: sqlite3.Connection, task_id: str | None, depends: list[str]) -> None:
    if task_id is not None and task_id in depends:
        raise ApiError(422, "INVALID_DEPENDS", "a task cannot depend on itself", field="depends")
    if depends:
        _statuses(conn, depends, "UNKNOWN_DEPENDENCY", "depends")
    # A brand-new task has no dependents, so it cannot close a cycle.
    if task_id is not None and task_id in _upstream(conn, depends, skip=task_id):
        raise ApiError(409, "DEPENDENCY_CYCLE", "depends would create a dependency cycle", field="depends")


def validate_dependents(conn: sqlite3.Connection, depends: list[str], dependents: list[str]) -> None:
    """Check `dependents` for a task being created with the given `depends`."""
    if not dependents:
        return
    found = _statuses(conn, dependents, "UNKNOWN_DEPENDENT", "dependents")

    # The new task sits between `depends` (upstream) and `dependents` (downstream):
    # a cycle forms if any dependent is already upstream of it.
    upstream = _upstream(conn, depends)
    looped = [d for d in dependents if d in upstream]
    if looped:
        raise ApiError(409, "DEPENDENCY_CYCLE", f"dependents would create a dependency cycle: {', '.join(looped)}", field="dependents")
    statuses = StatusSet.load(conn)
    done = [d for d in dependents if statuses.kind(found[d]) is Kind.DONE]
    if done:
        raise ApiError(409, "DEPENDENT_DONE", f"cannot add a dependency to DONE tasks: {', '.join(done)}; reopen them first", field="dependents", done=done)
    in_review = [d for d in dependents if statuses.kind(found[d]) is Kind.REVIEW]
    if in_review:
        raise ApiError(
            409, "DEPENDENT_IN_REVIEW",
            f"cannot add a dependency to tasks in REVIEW: {', '.join(in_review)}; approve or reject them first",
            field="dependents", in_review=in_review,
        )
    full = [tid for tid, n in conn.execute(
        f"SELECT task_id, COUNT(*) FROM task_depends WHERE task_id IN ({ph(len(dependents))}) GROUP BY task_id", dependents,
    ) if n >= config.LIST_MAX_ITEMS]
    if full:
        raise ApiError(422, "TOO_MANY_DEPENDS", f"tasks already have {config.LIST_MAX_ITEMS} depends: {', '.join(full)}", field="dependents")


def check_same_project(conn: sqlite3.Connection, project_id: str | None, ids: list[str], field: str) -> None:
    """Dependencies never cross projects: workers of one project can't see another's work."""
    if not ids:
        return
    other = [r[0] for r in conn.execute(
        f"SELECT id FROM tasks WHERE id IN ({ph(len(ids))}) AND project_id IS NOT ? ORDER BY num", [*ids, project_id],
    )]
    if other:
        raise ApiError(409, "CROSS_PROJECT_DEPENDENCY", f"tasks in another project: {', '.join(other)}", field=field, other=other)


# ---------- waiting invariant ----------

def sync_waiting(conn: sqlite3.Connection, task_id: str, actor: str | None, trigger: str) -> None:
    """Move a task between `waiting`/`paused` and the default `ready` status to
    match its dependencies (K7). Event types are the kind names."""
    task = load(conn, task_id)
    statuses = StatusSet.load(conn)
    kind = statuses.kind(task["status"])
    if kind in (Kind.DONE, Kind.REVIEW):
        return
    pending = pending_deps(conn, task["depends"])
    if pending:
        target = Kind.PAUSED if kind in (Kind.ACTIVE, Kind.PAUSED) else Kind.WAITING
        if kind is not target:
            update(conn, task, {"status": statuses.default(target)}, event=target.value, actor=actor,
                   meta={"trigger": trigger, "pending": pending})
    elif kind in (Kind.WAITING, Kind.PAUSED):
        update(conn, task, {"status": statuses.default(Kind.READY)}, event="ready", actor=actor, meta={"trigger": trigger})


def sync_dependents(conn: sqlite3.Connection, task_id: str, actor: str | None) -> None:
    for (dependent,) in conn.execute("SELECT task_id FROM task_depends WHERE depends_on = ?", (task_id,)).fetchall():
        sync_waiting(conn, dependent, actor, trigger=task_id)


def reconcile(conn: sqlite3.Connection) -> None:
    """Re-establish the waiting invariant for every task not of kind `done` (run at startup)."""
    cond, params = _not_done(conn)
    for (task_id,) in conn.execute(f"SELECT id FROM tasks WHERE {cond} ORDER BY num", params).fetchall():
        sync_waiting(conn, task_id, "system", trigger="startup")
