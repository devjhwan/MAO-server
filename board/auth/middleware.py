"""Bearer-token check for every request when MAO_AUTH=on (docs/design/deploy.md 5.4).

Order: public path -> parse `Authorization: Bearer <t>` -> look up the token ->
compare scopes. On success the principal goes to `request.state.principal` and
the `board.auth.context.principal` contextvar.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from board.auth import context
from board.auth.service import LastUsed, authenticate, scope_allows
from board.core.errors import ApiError

PUBLIC_PATHS = {"/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
READ_METHODS = {"GET", "HEAD"}


def is_public(method: str, path: str) -> bool:
    return method == "OPTIONS" or (method in READ_METHODS and path in PUBLIC_PATHS)


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def required_scope(method: str, path: str) -> str:
    if _under(path, "/auth/tokens"):
        return "admin"
    if path == "/auth/whoami":
        return "read"
    if method in READ_METHODS:
        return "read"
    if _under(path, "/statuses") or _under(path, "/transitions"):
        return "admin"
    return "write"


def _deny(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ApiError(status_code, code, message).to_body(),
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


def install(app: FastAPI, admin_token: str | None) -> None:
    """Add the auth middleware (only when MAO_AUTH=on)."""
    last_used = LastUsed()

    @app.middleware("http")
    async def _auth(request: Request, call_next):
        method, path = request.method, request.url.path
        if is_public(method, path):
            return await call_next(request)
        token = _bearer(request)
        if token is None:
            return _deny(401, "UNAUTHORIZED", "missing bearer token")
        principal = await run_in_threadpool(authenticate, request.app.state.db, token, admin_token, last_used)
        if principal is None:
            return _deny(401, "UNAUTHORIZED", "invalid token")
        need = required_scope(method, path)
        if not scope_allows(principal.scope, need):
            return _deny(403, "FORBIDDEN", f"needs scope {need}")
        request.state.principal = principal
        reset = context.principal.set(principal)
        try:
            return await call_next(request)
        finally:
            context.principal.reset(reset)
