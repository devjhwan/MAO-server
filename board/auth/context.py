"""Authenticated principal of the current request; None for the server's own work."""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    name: str
    scope: str  # "read" | "write" | "admin"


principal: ContextVar[Principal | None] = ContextVar("principal", default=None)


def current() -> Principal | None:
    return principal.get()
