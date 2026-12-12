import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from board import mcp
from board.auth import api as auth
from board.auth import middleware as auth_middleware
from board.auth.service import check_admin
from board.core import config, etag
from board.core.db import Database
from board.core.errors import ApiError
from board.flow import webhook
from board.flow.engine import Engine
from board.flow.github import GitHub
from board.flow.routines import Routines
from board.flow.worker import Worker
from board.issues import api as issues
from board.jobs import api as jobs
from board.measures import api as measures
from board.projects import api as projects


@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.worker.start()
    yield
    app.state.worker.stop()


def create_app(db_path: str | Path | None = None, github: GitHub | None = None, routines: Routines | None = None) -> FastAPI:
    app = FastAPI(title="MAO Server", version="0.4.0", lifespan=_lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    db = app.state.db = Database(db_path or config.DB_PATH)
    with db.transaction() as conn:
        check_admin(conn, config.ADMIN_TOKEN)
    app.state.worker = Worker(Engine(db, github or GitHub(config.GITHUB_TOKEN), routines or Routines()))
    auth_middleware.install(app, config.ADMIN_TOKEN)
    etag.install(app)
    for module in (projects, issues, jobs, measures, auth, webhook, mcp):
        app.include_router(module.router)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @app.exception_handler(RequestValidationError)
    async def _bad_request(request: Request, exc: RequestValidationError):
        message = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return await _api_error(request, ApiError(400, "INVALID_REQUEST", message))

    return app
