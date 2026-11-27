from fastapi import APIRouter, Request

from board import service
from board.api.deps import Actor, read, write
from board.models import Dispatcher, DispatcherHeartbeat, DispatcherUpdate

router = APIRouter()


@router.get("/dispatcher", response_model=Dispatcher)
def get_dispatcher(request: Request):
    with read(request) as conn:
        return service.get_dispatcher(conn)


@router.put("/dispatcher", response_model=Dispatcher)
def set_dispatcher(body: DispatcherUpdate, request: Request, actor: Actor):
    with write(request) as conn:
        return service.set_dispatcher(conn, body, actor)


@router.post("/dispatcher/heartbeat", response_model=Dispatcher)
def dispatcher_heartbeat(body: DispatcherHeartbeat, request: Request):
    with write(request) as conn:
        return service.dispatcher_heartbeat(conn, body)
