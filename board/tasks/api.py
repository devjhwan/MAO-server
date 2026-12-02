from fastapi import APIRouter, Request

from board.core.deps import Actor, read, write
from board.events.models import Event
from board.events.service import list_events
from board.tasks import queries, service
from board.tasks.ids import resolve
from board.tasks.models import Task, TaskPatch, TaskState, TaskStateChange

router = APIRouter()


@router.get("/tasks", response_model=list[Task])
def list_tasks(request: Request, workflow_id: str | None = None, project_id: str | None = None,
               state: TaskState | None = None):
    with read(request) as conn:
        return queries.list_tasks(conn, workflow_id.upper() if workflow_id else None, project_id, state)


@router.get("/tasks/{task_id}", response_model=Task)
def get_task(task_id: str, request: Request):
    with read(request) as conn:
        return queries.get_task(conn, resolve(conn, task_id))


@router.patch("/tasks/{task_id}", response_model=Task)
def update_task(task_id: str, body: TaskPatch, request: Request, actor: Actor):
    with write(request) as conn:
        return service.update_task(conn, resolve(conn, task_id), body, actor)


@router.post("/tasks/{task_id}/state", response_model=Task)
def change_state(task_id: str, body: TaskStateChange, request: Request, actor: Actor):
    with write(request) as conn:
        return service.change_state(conn, resolve(conn, task_id), body, actor)


@router.get("/tasks/{task_id}/history", response_model=list[Event])
def task_history(task_id: str, request: Request):
    with read(request) as conn:
        task_id = resolve(conn, task_id)
        events = list_events(conn, subject="task", subject_id=task_id, limit=10_000)
        if not events:
            queries.load(conn, task_id)  # 404 if the task never existed
        return events
