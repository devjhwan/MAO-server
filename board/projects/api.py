from typing import Annotated

from fastapi import APIRouter, Header, Request

from board.core import etag
from board.core.deps import read, write
from board.projects import service
from board.projects.models import Project, ProjectCreate, ProjectPatch

router = APIRouter()


@router.post("/projects", status_code=201, response_model=Project)
def create_project(body: ProjectCreate, request: Request):
    with write(request) as conn:
        return service.create_project(conn, body)


@router.get("/projects", response_model=list[Project])
def list_projects(request: Request):
    with read(request) as conn:
        return service.list_projects(conn)


@router.get("/projects/{project_id}")
def get_project(project_id: str, request: Request):
    with read(request) as conn:
        return service.get_details(conn, project_id)


@router.patch("/projects/{project_id}", response_model=Project)
def update_project(project_id: str, body: ProjectPatch, request: Request, if_match: Annotated[str | None, Header()] = None):
    """If-Match is compared with the ETag of the project as GET /projects lists it, without its events."""
    with write(request) as conn:
        etag.check_match(if_match, Project.model_validate(service.get_project(conn, project_id)).model_dump(mode="json"))
        return service.update_project(conn, project_id, body)
