from fastapi import APIRouter, Request

from board.core.deps import Actor, read, write
from board.tasks import service as tasks
from board.tasks.models import Task, TaskCreate
from board.workflows import requests, service
from board.workflows.models import (
    Claim, CriteriaPut, LeadIn, RepoMerged, RepoPatch, Request as RequestOut, RequestCreate, Resolve, Review, Transition, Workflow,
    WorkflowCreate, WorkflowPatch, WorkflowState, WorkflowSummary,
)

router = APIRouter()


@router.post("/workflows", status_code=201, response_model=Workflow)
def create_workflow(body: WorkflowCreate, request: Request, actor: Actor):
    with write(request) as conn:
        return service.create_workflow(conn, body, actor)


@router.get("/workflows", response_model=list[WorkflowSummary])
def list_workflows(request: Request, project_id: str | None = None, state: WorkflowState | None = None,
                   include_legacy: bool = False):
    with read(request) as conn:
        return service.list_workflows(conn, project_id, state, include_legacy)


@router.get("/workflows/{workflow_id}", response_model=Workflow)
def get_workflow(workflow_id: str, request: Request):
    with read(request) as conn:
        return service.get_workflow(conn, workflow_id)


@router.patch("/workflows/{workflow_id}", response_model=Workflow)
def update_workflow(workflow_id: str, body: WorkflowPatch, request: Request, actor: Actor):
    with write(request) as conn:
        return service.update_workflow(conn, workflow_id, body, actor)


@router.post("/workflows/{workflow_id}/transition", response_model=Workflow)
def transition(workflow_id: str, body: Transition, request: Request, actor: Actor):
    with write(request) as conn:
        return service.transition(conn, workflow_id, body, actor)


@router.put("/workflows/{workflow_id}/criteria", response_model=Workflow)
def put_criteria(workflow_id: str, body: CriteriaPut, request: Request, actor: Actor):
    with write(request) as conn:
        return service.put_criteria(conn, workflow_id, body, actor)


@router.post("/workflows/{workflow_id}/criteria/{num}/claim", response_model=Workflow)
def claim_criterion(workflow_id: str, num: int, body: Claim, request: Request, actor: Actor):
    with write(request) as conn:
        return service.claim_criterion(conn, workflow_id, num, body, actor)


@router.post("/workflows/{workflow_id}/criteria/{num}/review", response_model=Workflow)
def review_criterion(workflow_id: str, num: int, body: Review, request: Request, actor: Actor):
    with write(request) as conn:
        return service.review_criterion(conn, workflow_id, num, body, actor)


@router.post("/workflows/{workflow_id}/lead", response_model=Workflow)
def set_lead(workflow_id: str, body: LeadIn, request: Request, actor: Actor):
    with write(request) as conn:
        return service.set_lead(conn, workflow_id, body, actor)


@router.post("/workflows/{workflow_id}/heartbeat")
def heartbeat(workflow_id: str, body: LeadIn, request: Request, actor: Actor):
    with write(request) as conn:
        return service.heartbeat(conn, workflow_id, body, actor)


@router.patch("/workflows/{workflow_id}/repos/{name}", response_model=Workflow)
def set_repo(workflow_id: str, name: str, body: RepoPatch, request: Request, actor: Actor):
    with write(request) as conn:
        return service.set_repo(conn, workflow_id, name, body, actor)


@router.post("/workflows/{workflow_id}/repos/{name}/merged", response_model=Workflow)
def repo_merged(workflow_id: str, name: str, body: RepoMerged, request: Request, actor: Actor):
    with write(request) as conn:
        return service.repo_merged(conn, workflow_id, name, body, actor)


@router.post("/workflows/{workflow_id}/tasks", status_code=201, response_model=Task)
def create_task(workflow_id: str, body: TaskCreate, request: Request, actor: Actor):
    with write(request) as conn:
        return tasks.create_task(conn, workflow_id, body, actor)


@router.post("/workflows/{workflow_id}/requests", status_code=201, response_model=RequestOut)
def create_request(workflow_id: str, body: RequestCreate, request: Request, actor: Actor):
    with write(request) as conn:
        return requests.create(conn, workflow_id, body, actor)


@router.get("/requests", response_model=list[RequestOut])
def list_requests(request: Request, state: str | None = None, workflow_id: str | None = None,
                  project_id: str | None = None):
    with read(request) as conn:
        return requests.list_requests(conn, state, workflow_id.upper() if workflow_id else None, project_id)


@router.get("/requests/{request_id}", response_model=RequestOut)
def get_request(request_id: int, request: Request):
    with read(request) as conn:
        return requests.load(conn, request_id)


@router.post("/requests/{request_id}/resolve", response_model=RequestOut)
def resolve_request(request_id: int, body: Resolve, request: Request, actor: Actor):
    with write(request) as conn:
        return requests.resolve(conn, request_id, body, actor)
