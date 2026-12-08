"""Activity history: every change, with the name of the token that made it."""

import sqlite3

from board.auth import context
from board.core import clock


def record(conn: sqlite3.Connection, type_: str, project_id: str, job_id: int | None = None, detail: str = "") -> None:
    principal = context.current()
    conn.execute(
        "INSERT INTO events (project_id, job_id, type, detail, actor, at) VALUES (?, ?, ?, ?, ?, ?)",
        (project_id, job_id, type_, detail, principal.name if principal else None, clock.now()),
    )
