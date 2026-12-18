from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel

from board.core.events import SYSTEM
from board.core.models import Line, Strict

Scope = Literal["read", "write", "admin"]


def _not_system(name: str) -> str:
    if name == SYSTEM:
        raise ValueError(f"{SYSTEM!r} names the server's own changes")
    return name


class TokenCreate(Strict):
    name: Annotated[Line, AfterValidator(_not_system)]
    scope: Scope


class TokenInfo(BaseModel):
    """A token as listed: never the plaintext or its hash."""
    id: str
    name: str
    scope: Scope
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None


class TokenCreated(TokenInfo):
    token: str  # plaintext, shown only in the create response
