"""Task ID allocation: `<KEY>-<n>`, counted per project key.

The global `counters('task')` value stays as `num` (creation order, the only sort
key). The per-key counter lives in `counters('key:<KEY>')`, which outlives the
project, so a project re-created with the same key continues its numbering and
deleted IDs are never reused. Callers run inside a write transaction, so
allocation is serialized; a rolled-back request also rolls back its counters.

Resolution: every task ID a client sends (path, `/events?task_id=`, `depends`,
`dependents`) goes through `resolve`/`resolve_many` first, so lookups are
case-insensitive and old IDs (`task_aliases`) keep working. Services and stored
rows only ever see canonical IDs.
"""

import sqlite3

from board.core.errors import ApiError


def allocate(conn: sqlite3.Connection, project_id: str) -> tuple[str, int]:
    """Return `(task_id, num)` for a new task in `project_id` (must exist)."""
    if project_id is None:
        raise ValueError("allocate needs a project_id")
    row = conn.execute("SELECT key FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None or not row["key"]:
        raise ValueError(f"project {project_id} has no key")
    key = row["key"]
    num = conn.execute("UPDATE counters SET value = value + 1 WHERE name = 'task' RETURNING value").fetchone()[0]
    return next_key_id(conn, key), num


def next_key_id(conn: sqlite3.Connection, key: str) -> str:
    """Bump `counters('key:<KEY>')` and return `<KEY>-<n>` (also used by the TK- migration)."""
    n = conn.execute(
        "INSERT INTO counters (name, value) VALUES ('key:' || ?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value",
        (key,),
    ).fetchone()[0]
    return f"{key}-{n}"


def resolve(conn: sqlite3.Connection, raw: str) -> str:
    """Canonical ID for `raw`: upper-cased; an existing task wins, else an alias's
    target, else the upper-cased value (callers 404 later, or read a deleted
    task's events)."""
    c = raw.upper()
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (c,)).fetchone() is not None:
        return c
    row = conn.execute("SELECT new_id FROM task_aliases WHERE old_id = ?", (c,)).fetchone()
    return row["new_id"] if row is not None else c


def resolve_many(conn: sqlite3.Connection, ids: list[str], field: str) -> list[str]:
    """`resolve` each ID, keeping order; 422 INVALID_DEPENDS if two name one task."""
    out: list[str] = []
    for raw in ids:
        c = resolve(conn, raw)
        if c in out:
            raise ApiError(422, "INVALID_DEPENDS", f"duplicate task after id resolution: {c}", field=field)
        out.append(c)
    return out
