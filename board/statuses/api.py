from fastapi import APIRouter, Request, Response

from board.core.deps import read, write
from board.statuses import service
from board.statuses.models import (
    Status, StatusCreate, StatusPatch, StatusReset, Transition, TransitionCreate, TransitionPatch,
)

router = APIRouter()


@router.get("/statuses", response_model=list[Status])
def list_statuses(request: Request):
    with read(request) as conn:
        return service.list_statuses(conn)


@router.post("/statuses", status_code=201, response_model=Status)
def create_status(body: StatusCreate, request: Request):
    with write(request) as conn:
        return service.create_status(conn, body)


@router.post("/statuses/reset", response_model=StatusReset)
def reset_statuses(request: Request):
    with write(request) as conn:
        return service.reset_statuses(conn)


@router.get("/statuses/{status_id}", response_model=Status)
def get_status(status_id: str, request: Request):
    with read(request) as conn:
        return service.get_status(conn, status_id)


@router.patch("/statuses/{status_id}", response_model=Status)
def update_status(status_id: str, body: StatusPatch, request: Request):
    with write(request) as conn:
        return service.update_status(conn, status_id, body)


@router.delete("/statuses/{status_id}", status_code=204)
def delete_status(status_id: str, request: Request, expected_version: int | None = None):
    with write(request) as conn:
        service.delete_status(conn, status_id, expected_version)
    return Response(status_code=204)


@router.get("/transitions", response_model=list[Transition])
def list_transitions(request: Request):
    with read(request) as conn:
        return service.list_transitions(conn)


@router.post("/transitions", status_code=201, response_model=Transition)
def create_transition(body: TransitionCreate, request: Request):
    with write(request) as conn:
        return service.create_transition(conn, body)


@router.get("/transitions/{transition_id}", response_model=Transition)
def get_transition(transition_id: str, request: Request):
    with read(request) as conn:
        return service.get_transition(conn, transition_id)


@router.patch("/transitions/{transition_id}", response_model=Transition)
def update_transition(transition_id: str, body: TransitionPatch, request: Request):
    with write(request) as conn:
        return service.update_transition(conn, transition_id, body)


@router.delete("/transitions/{transition_id}", status_code=204)
def delete_transition(transition_id: str, request: Request, expected_version: int | None = None):
    with write(request) as conn:
        service.delete_transition(conn, transition_id, expected_version)
    return Response(status_code=204)
