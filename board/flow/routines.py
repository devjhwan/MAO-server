"""Starts Claude Code cloud sessions with the routine API (research preview)."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

from board.core import clock


class StartRefused(Exception):
    """No session was started. `retry`: it may be tried again later (the API was not reached, or answered 429),
    from `retry_at` when the answer said so (Retry-After)."""

    def __init__(self, reason: str, retry: bool = False, retry_at: datetime | None = None) -> None:
        super().__init__(reason)
        self.retry, self.retry_at = retry, retry_at


class StartUnknown(Exception):
    """The answer got lost: a session may or may not be running."""


class Routines:
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url="https://api.anthropic.com", timeout=60, transport=transport)

    def fire(self, routine_id: str, token: str, text: str) -> str:
        """Start a session and return its URL. Never retried: each call may start one."""
        try:
            r = self._http.post(
                f"/v1/claude_code/routines/{routine_id}/fire", json={"text": text},
                headers={"Authorization": f"Bearer {token}", "anthropic-version": "2023-06-01",
                         "anthropic-beta": "experimental-cc-routine-2026-04-01"},
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise StartRefused(f"could not reach the routine API: {exc}", retry=True) from exc
        except httpx.HTTPError as exc:
            raise StartUnknown(f"no answer from the routine API: {exc!r}") from exc
        if r.status_code >= 500:
            raise StartUnknown(f"routine API answered {r.status_code}")
        if r.status_code >= 300:
            raise StartRefused(f"routine API answered {r.status_code}: {r.text[:300]}", retry=r.status_code == 429,
                               retry_at=retry_after(r.headers.get("retry-after")) if r.status_code == 429 else None)
        try:
            return r.json()["claude_code_session_url"]
        except (ValueError, KeyError, TypeError) as exc:
            raise StartUnknown("unexpected answer from the routine API") from exc


def retry_after(value: str | None) -> datetime | None:
    """When a Retry-After header (seconds, or an HTTP date) says to try again; None if absent or unreadable."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        try:
            return clock.utcnow() + timedelta(seconds=int(value))
        except OverflowError:  # later than any date: wait as long as a start may wait
            return datetime.max.replace(tzinfo=timezone.utc)
    try:
        at = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
