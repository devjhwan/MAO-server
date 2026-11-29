"""Change history: recording task events and reading them back."""

import json
import sqlite3
from typing import Any

from board.auth import context
from board.core.clock import now
from board.core.helpers import dumps
from board.tasks.queries import load


def record(
    conn: sqlite3.Connection, task_id: str, type_: str, actor: str | None, version: int,
    changes: dict[str, list[Any]], meta: dict[str, Any] | None = None,
) -> None:
    """Insert one event. `token` is the authenticated principal's name (None with
    MAO_AUTH=off or outside a request); `actor` stays as sent in X-Actor."""
    principal = context.current()
    conn.execute(
        "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at, token) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (task_id, type_, actor, version, dumps(changes), dumps(meta) if meta else None, now(),
         principal.name if principal else None),
    )


def _event(row: sqlite3.Row) -> dict[str, Any]:
    ev = dict(row)
    ev["changes"] = json.loads(ev["changes"])
    ev["meta"] = json.loads(ev["meta"]) if ev["meta"] else None
    return ev


def task_history(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
    if not rows:
        load(conn, task_id)  # 404 if the task never existed
    return [_event(r) for r in rows]


def list_events(conn: sqlite3.Connection, after: int = 0, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM task_events WHERE id > ?", [after]
    if task_id is not None:
        sql += " AND task_id = ?"
        params.append(task_id)
    return [_event(r) for r in conn.execute(sql + " ORDER BY id LIMIT ?", [*params, limit])]
