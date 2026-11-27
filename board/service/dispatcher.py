"""Dispatcher state: an on/off switch (set by the orchestrator or a person) and the
last report of the launcher process that starts workers while the switch is on."""

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from board import config
from board.models import DispatcherHeartbeat, DispatcherUpdate
from board.service import common
from board.service.common import dumps, now


def get_dispatcher(conn: sqlite3.Connection) -> dict[str, Any]:
    row = dict(conn.execute("SELECT * FROM dispatcher WHERE id = 1").fetchone())
    seen = row["last_seen"]
    alive = seen is not None and (
        common.utcnow() - datetime.fromisoformat(seen.replace("Z", "+00:00"))
        <= timedelta(seconds=config.DISPATCHER_STALE_SECONDS)
    )
    return {
        "enabled": bool(row["enabled"]), "alive": alive, "last_seen": seen,
        "updated_at": row["updated_at"], "updated_by": row["updated_by"],
        "workers": json.loads(row["workers"]) if alive else [],
    }


def set_dispatcher(conn: sqlite3.Connection, body: DispatcherUpdate, actor: str | None) -> dict[str, Any]:
    conn.execute(
        "UPDATE dispatcher SET enabled = ?, updated_at = ?, updated_by = ? WHERE id = 1",
        (int(body.enabled), now(), actor),
    )
    return get_dispatcher(conn)


def dispatcher_heartbeat(conn: sqlite3.Connection, body: DispatcherHeartbeat) -> dict[str, Any]:
    """The dispatcher reports its running workers and reads the switch back."""
    workers = [w.model_dump() for w in body.workers]
    conn.execute("UPDATE dispatcher SET last_seen = ?, workers = ? WHERE id = 1", (now(), dumps(workers)))
    return get_dispatcher(conn)
