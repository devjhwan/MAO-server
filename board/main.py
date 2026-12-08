import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from board.auth import api as auth
from board.auth import middleware as auth_middleware
from board.auth.service import check_admin_available, check_settings
from board.core import config
from board.core.db import Database
from board.core.errors import ApiError
from board.core.migrations import migrate
from board.events import api as events
from board.events.service import purge_tool_events
from board.projects import api as projects
from board.projects.inbox import ensure_inbox
from board.tasks import api as tasks
from board.workflows import api as workflows
from board.workflows.requests import retire_start_approval

_LOC_PREFIXES = {"body", "query", "path"}
log = logging.getLogger("mao")


def _sweep(db: Database) -> None:
    try:
        with db.transaction(write=True) as conn:
            purge_tool_events(conn)
    except Exception:
        log.exception("housekeeping sweep failed")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Background housekeeping: drops old tool events (docs/design/workflow-model.md 9)."""
    stop = asyncio.Event()

    async def sweeper() -> None:
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=config.SWEEP_SECONDS)
                return
            except asyncio.TimeoutError:
                await asyncio.to_thread(_sweep, app.state.db)

    task = asyncio.create_task(sweeper())
    yield
    stop.set()
    await task


def create_app(db_path: str | Path | None = None) -> FastAPI:
    auth_on = check_settings(config.AUTH, config.ADMIN_TOKEN)
    cors_origins = config.cors_origins(config.CORS_ORIGINS)
    app = FastAPI(title="MAO Server", version="0.1.0", lifespan=_lifespan)
    app.state.db = Database(db_path or config.DB_PATH)
    app.state.auth_on = auth_on
    app.state.before_write = lambda conn: None  # hook for work every write must see first (board.core.deps.write)
    migrate(app.state.db)  # task board (v1) -> workflows (v2) once
    with app.state.db.transaction(write=True) as conn:
        ensure_inbox(conn)
        retire_start_approval(conn)
        if auth_on:
            check_admin_available(conn, config.ADMIN_TOKEN)
    if auth_on:
        auth_middleware.install(app, config.ADMIN_TOKEN)
    if cors_origins:  # added after auth, so it wraps it: preflight and 401/403 get CORS headers
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Actor"],
            allow_credentials=False,
            max_age=600,
        )
    app.include_router(workflows.router)
    app.include_router(tasks.router)
    app.include_router(events.router)
    app.include_router(projects.router)
    app.include_router(auth.router)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        details = []
        for e in exc.errors():
            loc = [str(x) for x in e["loc"]]
            if loc and loc[0] in _LOC_PREFIXES:
                loc = loc[1:]
            msg = str(e["msg"]).removeprefix("Value error, ")
            details.append({"field": ".".join(loc) or None, "type": e["type"], "message": msg})
        summary = "; ".join(
            f"{d['field']}: {d['message']}" if d["field"] else d["message"] for d in details
        )
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "VALIDATION_ERROR", "message": summary, "details": details}},
        )

    return app
