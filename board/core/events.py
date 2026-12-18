"""Activity history of projects, jobs and issues: every change, with the name of the token that made it."""

import sqlite3
from typing import Literal

from board.auth import context
from board.core import clock

SYSTEM = "system"  # the actor of the server's own changes; no token may be named so
ItemType = Literal["project", "job", "issue"]


def actor() -> str:
    principal = context.current()
    return principal.name if principal else SYSTEM


def record(conn: sqlite3.Connection, item_type: ItemType, item_id: str | int, action: str, detail: str = "") -> None:
    conn.execute("INSERT INTO events (item_type, item_id, action, detail, actor, at) VALUES (?, ?, ?, ?, ?, ?)",
                 (item_type, str(item_id), action, detail, actor(), clock.now()))


def of_item(conn: sqlite3.Connection, item_type: ItemType, item_id: str | int) -> list[dict]:
    """The events of one item, oldest first."""
    return [dict(r) for r in conn.execute("SELECT * FROM events WHERE item_type = ? AND item_id = ? ORDER BY id",
                                          (item_type, str(item_id)))]
