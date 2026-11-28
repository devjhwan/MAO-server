"""Server clock. Call through the module (`clock.utcnow()`) so tests can patch it."""

from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)  # single clock source; tests patch it


def fmt_time(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def now() -> str:
    return fmt_time(utcnow())
