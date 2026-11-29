"""Authenticated principal of the current request (docs/design/deploy.md 5.4).

The auth middleware sets it; it stays None with MAO_AUTH=off, for the lease sweep
and for startup work.
"""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    name: str
    scope: str  # "read" | "write" | "admin"


principal: ContextVar[Principal | None] = ContextVar("principal", default=None)


def current() -> Principal | None:
    return principal.get()
