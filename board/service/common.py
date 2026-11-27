"""Shared constants and small helpers for the service modules."""

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from board import config
from board.errors import ApiError
from board.models import Priority, Status

WAITING, TODO, IN_PROGRESS, REVIEW, PAUSED, DONE = (
    Status.WAITING, Status.TODO, Status.IN_PROGRESS, Status.REVIEW, Status.PAUSED, Status.DONE,
)
LEASED = (IN_PROGRESS, REVIEW)  # statuses in which a worker can hold a lease
AUTOMATIC = (WAITING, PAUSED)
STARTED = (IN_PROGRESS, PAUSED)

JSON_FIELDS = ("input_files", "constraints", "acceptance_criteria", "artifacts")
TASK_FIELDS = (
    "project_id", "status", "priority", "assignee", "reviewer", "goal", "context", "input_files",
    "constraints", "depends", "acceptance_criteria", "artifacts",
)
PRIORITIES = list(Priority)
PRIORITY_RANK = {p.value: i for i, p in enumerate(PRIORITIES)}  # CRITICAL=0 ... LOW=3


def utcnow() -> datetime:
    return datetime.now(timezone.utc)  # single clock source; tests patch it


def fmt_time(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def now() -> str:
    return fmt_time(utcnow())


def new_lease(seconds: int | None) -> dict[str, str]:
    expires = utcnow() + timedelta(seconds=seconds or config.LEASE_DEFAULT_SECONDS)
    return {"lease_id": uuid.uuid4().hex, "lease_expires_at": fmt_time(expires)}


def ph(n: int) -> str:
    return ",".join("?" * n)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def check_version(item: dict[str, Any], expected: int | None) -> None:
    if expected is not None and expected != item["version"]:
        raise ApiError(
            409, "VERSION_CONFLICT",
            f"expected version {expected}, current version is {item['version']}",
            current_version=item["version"],
        )


def lease_lost(status: str) -> ApiError:
    return ApiError(409, "LEASE_LOST", "lease is no longer held; stop working on this task", status=status)


def set_columns(conn: sqlite3.Connection, table: str, row_id: str, cols: dict[str, Any]) -> None:
    """UPDATE the given columns, bump version and updated_at. Column names come from
    model field names, never from raw user input."""
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id = ?", [*cols.values(), now(), row_id])


def record(
    conn: sqlite3.Connection, task_id: str, type_: str, actor: str | None, version: int,
    changes: dict[str, list[Any]], meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, type_, actor, version, dumps(changes), dumps(meta) if meta else None, now()),
    )


def truncate_bytes(text: str, max_bytes: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."
