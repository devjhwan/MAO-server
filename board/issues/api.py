from typing import Annotated, Callable

from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from board.core.deps import read, write
from board.core.errors import ApiError
from board.issues import service
from board.issues.models import IssueClose, IssueCreate, IssuePatch, IssueQuery, JobIssue
from board.jobs.service import set_issue


class _BadRequest(APIRoute):
    """A request these routes cannot read is answered 400, not FastAPI's 422."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def run(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                message = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
                raise ApiError(400, "INVALID_REQUEST", message) from None
        return run


router = APIRouter(route_class=_BadRequest)


@router.post("/issues", status_code=201)
def create_issue(body: IssueCreate, request: Request):
    with write(request) as conn:
        return service.create_issue(conn, body)


@router.get("/issues")
def list_issues(query: Annotated[IssueQuery, Query()], request: Request):
    with read(request) as conn:
        return service.list_issues(conn, query)


@router.get("/issues/{issue_id}")
def get_issue(issue_id: int, request: Request):
    with read(request) as conn:
        return service.get_details(conn, issue_id)


@router.patch("/issues/{issue_id}")
def update_issue(issue_id: int, body: IssuePatch, request: Request):
    with write(request) as conn:
        return service.update_issue(conn, issue_id, body)


@router.post("/issues/{issue_id}/close")
def close_issue(issue_id: int, body: IssueClose, request: Request):
    with write(request) as conn:
        return service.close_issue(conn, issue_id, body)


@router.post("/issues/{issue_id}/reopen")
def reopen_issue(issue_id: int, request: Request):
    with write(request) as conn:
        return service.reopen_issue(conn, issue_id)


@router.put("/jobs/{job_id}/issue")
def set_job_issue(job_id: int, body: JobIssue, request: Request):
    with write(request) as conn:
        return set_issue(conn, job_id, body.issue_id)
