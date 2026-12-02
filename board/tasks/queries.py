"""Reading tasks."""

import json
import sqlite3
from typing import Any

from board.core.errors import ApiError

JSON_FIELDS = ("constraints", "inputs", "criteria", "artifacts")
BOOL_FIELDS = ("planned", "edited", "concern")


def hydrate(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    task = dict(row)
    for f in JSON_FIELDS:
        task[f] = json.loads(task[f])
    for f in BOOL_FIELDS:
        task[f] = bool(task[f])
    task["legacy"] = json.loads(task["legacy"]) if task["legacy"] else None
    task["former_ids"] = [
        r[0] for r in conn.execute("SELECT old_id FROM task_aliases WHERE new_id = ? ORDER BY old_id", (task["id"],))
    ]
    return task


def load(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"task {task_id} not found")
    return row


def get_task(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    return hydrate(conn, load(conn, task_id))


def workflow_tasks(conn: sqlite3.Connection, workflow_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM tasks WHERE workflow_id = ? ORDER BY position, num", (workflow_id,)).fetchall()
    return [hydrate(conn, r) for r in rows]


def list_tasks(
    conn: sqlite3.Connection, workflow_id: str | None = None, project_id: str | None = None, state: str | None = None,
) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM tasks WHERE 1 = 1", []
    for col, val in (("workflow_id", workflow_id), ("project_id", project_id), ("state", state)):
        if val is not None:
            sql += f" AND {col} = ?"
            params.append(val)
    return [hydrate(conn, r) for r in conn.execute(sql + " ORDER BY workflow_id, position, num", params)]


def counts(conn: sqlite3.Connection, workflow_id: str) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT state, COUNT(*) FROM tasks WHERE workflow_id = ? GROUP BY state", (workflow_id,))}


def plan_started(conn: sqlite3.Connection, workflow_id: str) -> bool:
    """The plan is fixed once any task of the workflow has been started."""
    return conn.execute(
        "SELECT 1 FROM tasks WHERE workflow_id = ? AND started_at IS NOT NULL LIMIT 1", (workflow_id,)
    ).fetchone() is not None
