"""Small helpers shared by the domain services."""

import json
import sqlite3
from typing import Any

from board.core.clock import now
from board.core.errors import ApiError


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


def set_columns(conn: sqlite3.Connection, table: str, row_id: str, cols: dict[str, Any]) -> None:
    """UPDATE the given columns, bump version and updated_at. Column names come from
    model field names, never from raw user input."""
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id = ?", [*cols.values(), now(), row_id])


def truncate_bytes(text: str, max_bytes: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."
