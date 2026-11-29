"""Request/response models of the token management API (docs/design/deploy.md 5.5)."""

from typing import Literal

from pydantic import BaseModel

from board.core.fields import text
from board.core.models import Strict

TOKEN_NAME_MAX_BYTES = 64
TokenName = text(TOKEN_NAME_MAX_BYTES, required=True, one_line=True)
Scope = Literal["read", "write", "admin"]  # same as board.auth.service.SCOPES


class TokenCreate(Strict):
    name: TokenName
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


class WhoAmI(BaseModel):
    auth: Literal["on", "off"]
    name: str | None
    scope: Scope
