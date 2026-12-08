from typing import Literal

from pydantic import BaseModel

from board.core.models import Line, Strict

Scope = Literal["read", "write", "admin"]


class TokenCreate(Strict):
    name: Line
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
