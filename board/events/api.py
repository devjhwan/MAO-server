"""Routes for events. Only core and auth imports, so every domain can record events
without an import cycle (scripts/test_changed.py relies on the package graph)."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from board.core.deps import Actor, read, write
from board.core.errors import ApiError
from board.events import service
from board.events.models import Event, Subject, ToolEvent

router = APIRouter()


def _workflow(conn, raw: str) -> tuple[str, str]:
    row = conn.execute("SELECT id, project_id FROM workflows WHERE id = ?", (raw.upper(),)).fetchone()
    if row is None:
        raise ApiError(404, "WORKFLOW_NOT_FOUND", f"workflow {raw} not found")
    return row["id"], row["project_id"]


def _task_id(conn, raw: str) -> str:
    """Same rule as board.tasks.ids.resolve: upper-case, then old-ID aliases."""
    c = raw.upper()
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (c,)).fetchone() is not None:
        return c
    row = conn.execute("SELECT new_id FROM task_aliases WHERE old_id = ?", (c,)).fetchone()
    return row["new_id"] if row is not None else c


@router.get("/events", response_model=list[Event])
def list_events(
    request: Request, after: Annotated[int, Query(ge=0)] = 0, workflow_id: str | None = None,
    task_id: str | None = None, subject: Subject | None = None, project_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    with read(request) as conn:
        subject_id = None
        if task_id is not None:
            subject, subject_id = "task", _task_id(conn, task_id)
        return service.list_events(
            conn, after, workflow_id=workflow_id.upper() if workflow_id else None, subject=subject,
            subject_id=subject_id, project_id=project_id, limit=limit,
        )


@router.get("/workflows/{workflow_id}/events", response_model=list[Event])
def workflow_events(workflow_id: str, request: Request, after: Annotated[int, Query(ge=0)] = 0,
                    limit: Annotated[int, Query(ge=1, le=500)] = 100):
    with read(request) as conn:
        wf_id, _ = _workflow(conn, workflow_id)
        return service.list_events(conn, after, workflow_id=wf_id, limit=limit)


@router.post("/events/tool", status_code=201)
def tool_event(body: ToolEvent, request: Request, actor: Actor):
    with write(request) as conn:
        wf_id, project_id = _workflow(conn, body.workflow_id)
        return {"id": service.record_tool(conn, {**body.model_dump(), "workflow_id": wf_id}, actor, project_id)}
