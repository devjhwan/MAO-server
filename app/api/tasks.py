import sqlite3
from contextlib import contextmanager
from typing import Annotated, Iterator

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app import service
from app.db import Database
from app.errors import ApiError
from app.models import (
    Board,
    ClaimRequest,
    Event,
    HeartbeatRequest,
    Lease,
    Priority,
    Status,
    StatusChange,
    Task,
    TaskCreate,
    TaskPatch,
)

router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


@contextmanager
def _write(request: Request) -> Iterator[sqlite3.Connection]:
    """Write transaction that first expires stale leases, so every write sees them.

    The request body runs inside a savepoint: if it fails with an ApiError (e.g. a
    late heartbeat getting LEASE_LOST), only its own changes are undone and the
    lease expiry is still committed.
    """
    error: ApiError | None = None
    with _db(request).transaction(write=True) as conn:
        service.expire_leases(conn)
        conn.execute("SAVEPOINT request")
        try:
            yield conn
        except ApiError as e:
            conn.execute("ROLLBACK TO request")
            error = e
        conn.execute("RELEASE request")
    if error is not None:
        raise error


def get_actor(x_actor: Annotated[str | None, Header(max_length=64)] = None) -> str | None:
    """Optional `X-Actor` header recorded in the change history."""
    return x_actor


Actor = Annotated[str | None, Depends(get_actor)]


@router.post("/tasks", status_code=201, response_model=Task)
def create_task(body: TaskCreate, request: Request, actor: Actor):
    with _write(request) as conn:
        return service.create_task(conn, body, actor)


@router.get("/tasks", response_model=list[Task])
def list_tasks(
    request: Request,
    status: Status | None = None,
    assignee: str | None = None,
    priority: Priority | None = None,
    reviewer: str | None = None,
    project_id: str | None = None,
):
    with _db(request).transaction() as conn:
        return service.list_tasks(conn, status, assignee, priority, reviewer, project_id)


@router.post(
    "/tasks/claim-next",
    response_model=Task,
    responses={204: {"description": "No claimable task"}},
)
def claim_next(body: ClaimRequest, request: Request, actor: Actor):
    with _write(request) as conn:
        task = service.claim_next(conn, body, actor)
    if task is None:
        return Response(status_code=204)
    return task


@router.get("/tasks/{task_id}", response_model=Task)
def get_task(task_id: str, request: Request):
    with _db(request).transaction() as conn:
        return service.get_task(conn, task_id)


@router.patch("/tasks/{task_id}", response_model=Task)
def update_task(task_id: str, body: TaskPatch, request: Request, actor: Actor):
    with _write(request) as conn:
        return service.update_task(conn, task_id, body, actor)


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(
    task_id: str, request: Request, actor: Actor, expected_version: int | None = None
):
    with _write(request) as conn:
        service.delete_task(conn, task_id, expected_version, actor)
    return Response(status_code=204)


@router.post("/tasks/{task_id}/status", response_model=Task)
def change_status(task_id: str, body: StatusChange, request: Request, actor: Actor):
    with _write(request) as conn:
        return service.change_status(conn, task_id, body, actor)


@router.post("/tasks/{task_id}/heartbeat", response_model=Lease)
def heartbeat(task_id: str, body: HeartbeatRequest, request: Request):
    with _write(request) as conn:
        return service.heartbeat(conn, task_id, body)


@router.get("/tasks/{task_id}/history", response_model=list[Event])
def task_history(task_id: str, request: Request):
    with _db(request).transaction() as conn:
        return service.task_history(conn, task_id)


@router.get("/events", response_model=list[Event])
def list_events(
    request: Request,
    after: Annotated[int, Query(ge=0)] = 0,
    task_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    with _db(request).transaction() as conn:
        return service.list_events(conn, after, task_id, limit)


@router.get("/board", response_model=Board)
def get_board(request: Request, project_id: str | None = None):
    with _db(request).transaction() as conn:
        return service.board(conn, project_id)
