from fastapi import APIRouter, Request, Response

from app import service
from app.api.tasks import _db, _write
from app.models import Project, ProjectCreate, ProjectPatch

router = APIRouter()


@router.post("/projects", status_code=201, response_model=Project)
def create_project(body: ProjectCreate, request: Request):
    with _write(request) as conn:
        return service.create_project(conn, body)


@router.get("/projects", response_model=list[Project])
def list_projects(request: Request):
    with _db(request).transaction() as conn:
        return service.list_projects(conn)


@router.get("/projects/{project_id}", response_model=Project)
def get_project(project_id: str, request: Request):
    with _db(request).transaction() as conn:
        return service.get_project(conn, project_id)


@router.patch("/projects/{project_id}", response_model=Project)
def update_project(project_id: str, body: ProjectPatch, request: Request):
    with _write(request) as conn:
        return service.update_project(conn, project_id, body)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, request: Request, expected_version: int | None = None):
    with _write(request) as conn:
        service.delete_project(conn, project_id, expected_version)
    return Response(status_code=204)
