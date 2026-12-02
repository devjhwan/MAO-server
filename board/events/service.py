"""Activity history (docs/design/workflow-model.md 9): every change the services make,
plus tool calls reported by Claude Code hooks."""

import json
import sqlite3
from datetime import timedelta
from typing import Any

from board.auth import context
from board.core import clock, config
from board.core.helpers import dumps, truncate_bytes

SUBJECTS = ("project", "workflow", "criterion", "task", "request", "session", "tool")


def record(
    conn: sqlite3.Connection, subject: str, subject_id: str | None, type_: str, actor: str | None, *,
    project_id: str | None = None, workflow_id: str | None = None, version: int | None = None,
    changes: dict[str, list[Any]] | None = None, meta: dict[str, Any] | None = None,
) -> int:
    """Insert one event and return its id. `token` is the authenticated principal's
    name (None with MAO_AUTH=off or outside a request); `actor` is the X-Actor header."""
    principal = context.current()
    cur = conn.execute(
        "INSERT INTO events (project_id, workflow_id, subject, subject_id, type, actor, token, version,"
        " changes, meta, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (project_id, workflow_id, subject, subject_id, type_, actor, principal.name if principal else None,
         version, dumps(changes or {}), dumps(meta) if meta else None, clock.now()),
    )
    return cur.lastrowid


def diff(before: dict[str, Any], after: dict[str, Any], fields: list[str] | tuple[str, ...]) -> dict[str, list[Any]]:
    return {f: [before[f], after[f]] for f in fields if before.get(f) != after.get(f)}


def _event(row: sqlite3.Row) -> dict[str, Any]:
    ev = dict(row)
    ev["changes"] = json.loads(ev["changes"])
    ev["meta"] = json.loads(ev["meta"]) if ev["meta"] else None
    return ev


def list_events(
    conn: sqlite3.Connection, after: int = 0, *, workflow_id: str | None = None, subject: str | None = None,
    subject_id: str | None = None, project_id: str | None = None, limit: int = 100,
) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM events WHERE id > ?", [after]
    for col, val in (("workflow_id", workflow_id), ("subject", subject), ("subject_id", subject_id), ("project_id", project_id)):
        if val is not None:
            sql += f" AND {col} = ?"
            params.append(val)
    return [_event(r) for r in conn.execute(sql + " ORDER BY id LIMIT ?", [*params, limit])]


def last_event_at(conn: sqlite3.Connection, workflow_id: str) -> str | None:
    row = conn.execute("SELECT MAX(at) FROM events WHERE workflow_id = ?", (workflow_id,)).fetchone()
    return row[0]


def record_tool(conn: sqlite3.Connection, body: dict[str, Any], actor: str | None, project_id: str) -> int:
    meta = {k: body[k] for k in ("session_id", "agent_id", "ok", "duration_ms", "transcript_path") if body.get(k) is not None}
    if body.get("target"):
        meta["target"] = truncate_bytes(body["target"], config.TOOL_TARGET_MAX_BYTES)
    return record(conn, "tool", body["tool"], "tool_call", actor, project_id=project_id,
                  workflow_id=body["workflow_id"], meta=meta)


def purge_tool_events(conn: sqlite3.Connection) -> int:
    """Drop tool events of workflows finished more than TOOL_EVENT_RETENTION_DAYS ago."""
    cutoff = clock.fmt_time(clock.utcnow() - timedelta(days=config.TOOL_EVENT_RETENTION_DAYS))
    cur = conn.execute(
        "DELETE FROM events WHERE subject = 'tool' AND workflow_id IN ("
        " SELECT id FROM workflows WHERE state IN ('done', 'abandoned') AND done_at IS NOT NULL AND done_at < ?)",
        (cutoff,),
    )
    return cur.rowcount
