"""Authenticated principal of the current request (docs/design/deploy.md 5.4).

The auth middleware sets it; it stays None with MAO_AUTH=off, for the lease sweep
and for startup work.
"""

from contextvars import ContextVar
from dataclasses import dataclass


from board.core.errors import ApiError


@dataclass(frozen=True)
class Principal:
    name: str
    scope: str  # "read" | "write" | "admin"
    kind: str = "agent"  # "human" | "agent"


principal: ContextVar[Principal | None] = ContextVar("principal", default=None)


def current() -> Principal | None:
    return principal.get()


def is_human() -> bool | None:
    """True/False for an authenticated request; None with MAO_AUTH=off (nothing to check)."""
    p = principal.get()
    return None if p is None else p.kind == "human"


def require_human(what: str) -> None:
    """403 HUMAN_REQUIRED unless a human token made the request (no check with MAO_AUTH=off)."""
    if is_human() is False:
        raise ApiError(403, "HUMAN_REQUIRED", f"{what} needs a human token")
