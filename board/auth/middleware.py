"""Bearer-token check for every request except the public paths. The GitHub webhook
is public here because it checks its own signature."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from board.auth import context
from board.auth.service import LastUsed, authenticate, scope_allows
from board.core.errors import ApiError

PUBLIC = {("GET", "/health"), ("POST", "/webhooks/github")}


def required_scope(method: str, path: str) -> str:
    if path.startswith("/auth/") or (path.startswith("/projects") and method != "GET"):
        return "admin"
    return "read" if method == "GET" else "write"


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
    last_used = LastUsed()

    @app.middleware("http")
    async def _auth(request: Request, call_next):
        method, path = request.method, request.url.path
        if (method, path) in PUBLIC:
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
        reset = context.principal.set(principal)
        try:
            return await call_next(request)
        finally:
            context.principal.reset(reset)
