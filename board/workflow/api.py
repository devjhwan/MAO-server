from fastapi import APIRouter, Request, Response

from board.core.deps import Actor, write
from board.tasks.ids import resolve
from board.tasks.models import Task
from board.workflow import service
from board.workflow.models import ClaimRequest, HeartbeatRequest, Lease, StatusChange

router = APIRouter()


@router.post("/tasks/claim-next", response_model=Task, responses={204: {"description": "No claimable task"}})
def claim_next(body: ClaimRequest, request: Request, actor: Actor):
    with write(request) as conn:
        task = service.claim_next(conn, body, actor)
    return Response(status_code=204) if task is None else task


@router.post("/tasks/{task_id}/status", response_model=Task)
def change_status(task_id: str, body: StatusChange, request: Request, actor: Actor):
    with write(request) as conn:
        return service.change_status(conn, resolve(conn, task_id), body, actor)


@router.post("/tasks/{task_id}/heartbeat", response_model=Lease)
def heartbeat(task_id: str, body: HeartbeatRequest, request: Request):
    with write(request) as conn:
        return service.heartbeat(conn, resolve(conn, task_id), body)
