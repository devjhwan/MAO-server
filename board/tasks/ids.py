"""Task ID allocation: `<KEY>-<n>`, counted per project key.

The global `counters('task')` value stays as `num` (creation order, the only sort
key). The per-key counter lives in `counters('key:<KEY>')`, which outlives the
project, so a project re-created with the same key continues its numbering and
deleted IDs are never reused. Callers run inside a write transaction, so
allocation is serialized; a rolled-back request also rolls back its counters.
"""

import sqlite3


def allocate(conn: sqlite3.Connection, project_id: str) -> tuple[str, int]:
    """Return `(task_id, num)` for a new task in `project_id` (must exist)."""
    if project_id is None:
        raise ValueError("allocate needs a project_id")
    row = conn.execute("SELECT key FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None or not row["key"]:
        raise ValueError(f"project {project_id} has no key")
    key = row["key"]
    num = conn.execute("UPDATE counters SET value = value + 1 WHERE name = 'task' RETURNING value").fetchone()[0]
    n = conn.execute(
        "INSERT INTO counters (name, value) VALUES ('key:' || ?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value",
        (key,),
    ).fetchone()[0]
    return f"{key}-{n}", num
