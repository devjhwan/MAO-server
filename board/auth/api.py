"""Routes `/auth/tokens` (create/list/revoke) and `/auth/whoami` (docs/design/deploy.md 5.5).

Scopes are enforced by board/auth/middleware.py when MAO_AUTH=on; with
MAO_AUTH=off these routes need no token.
"""

from fastapi import APIRouter, Request, Response

from board.auth import context, service
from board.auth.models import TokenCreate, TokenCreated, TokenInfo, WhoAmI
from board.core.deps import read, write
from board.core.errors import ApiError

router = APIRouter()


@router.post("/auth/tokens", status_code=201, response_model=TokenCreated)
def create_token(body: TokenCreate, request: Request):
    with write(request) as conn:
        if service.name_taken(conn, body.name):
            raise ApiError(409, "TOKEN_NAME_TAKEN", f"token name {body.name!r} is already used", field="name")
        token_id, plaintext = service.create_token(conn, body.name, body.scope, body.kind)
        return {**service.get_token(conn, token_id), "token": plaintext}


@router.get("/auth/tokens", response_model=list[TokenInfo])
def list_tokens(request: Request):
    with read(request) as conn:
        return service.list_tokens(conn)


@router.delete("/auth/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str, request: Request):
    with write(request) as conn:
        if not service.revoke_token(conn, token_id):
            raise ApiError(404, "TOKEN_NOT_FOUND", f"token {token_id} not found or already revoked")
    return Response(status_code=204)


@router.get("/auth/whoami", response_model=WhoAmI)
def whoami(request: Request):
    if not request.app.state.auth_on:
        return {"auth": "off", "name": None, "scope": "admin", "kind": "human"}
    p = context.current()
    return {"auth": "on", "name": p.name, "scope": p.scope, "kind": p.kind}
