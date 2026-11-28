from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from board.core.deps import Actor, read, write
from board.statuses.models import Kind
from board.tasks import events, queries, service
from board.tasks.ids import resolve
from board.tasks.models import Board, Event, Priority, Task, TaskCreate, TaskPatch

router = APIRouter()


@router.post("/tasks", status_code=201, response_model=Task)
def create_task(body: TaskCreate, request: Request, actor: Actor):
    with write(request) as conn:
        return service.create_task(conn, body, actor)


@router.get("/tasks", response_model=list[Task])
def list_tasks(
    request: Request, status: str | None = None, assignee: str | None = None,
    priority: Priority | None = None, reviewer: str | None = None, project_id: str | None = None,
    kind: Kind | None = None,
):
    with read(request) as conn:
        return queries.list_tasks(conn, status, assignee, priority, reviewer, project_id, kind)


@router.get("/tasks/{task_id}", response_model=Task)
def get_task(task_id: str, request: Request):
    with read(request) as conn:
        return queries.get_task(conn, resolve(conn, task_id))


@router.patch("/tasks/{task_id}", response_model=Task)
def update_task(task_id: str, body: TaskPatch, request: Request, actor: Actor):
    with write(request) as conn:
        return service.update_task(conn, resolve(conn, task_id), body, actor)


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: str, request: Request, actor: Actor, expected_version: int | None = None):
    with write(request) as conn:
        service.delete_task(conn, resolve(conn, task_id), expected_version, actor)
    return Response(status_code=204)


@router.get("/tasks/{task_id}/history", response_model=list[Event])
def task_history(task_id: str, request: Request):
    with read(request) as conn:
        return events.task_history(conn, resolve(conn, task_id))


@router.get("/events", response_model=list[Event])
def list_events(
    request: Request, after: Annotated[int, Query(ge=0)] = 0, task_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    with read(request) as conn:
        return events.list_events(conn, after, None if task_id is None else resolve(conn, task_id), limit)


@router.get("/board", response_model=Board)
def get_board(request: Request, project_id: str | None = None):
    with read(request) as conn:
        return queries.board(conn, project_id)
