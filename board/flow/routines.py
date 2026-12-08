"""Starts Claude Code cloud sessions with the routine API (research preview)."""

import httpx


class StartRefused(Exception):
    """No session was started."""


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
            raise StartRefused(f"could not reach the routine API: {exc}") from exc
        except httpx.HTTPError as exc:
            raise StartUnknown(f"no answer from the routine API: {exc!r}") from exc
        if r.status_code >= 500:
            raise StartUnknown(f"routine API answered {r.status_code}")
        if r.status_code >= 300:
            raise StartRefused(f"routine API answered {r.status_code}: {r.text[:300]}")
        try:
            return r.json()["claude_code_session_url"]
        except (ValueError, KeyError, TypeError) as exc:
            raise StartUnknown("unexpected answer from the routine API") from exc
