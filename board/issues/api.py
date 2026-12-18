from typing import Annotated

from fastapi import APIRouter, Header, Query, Request

from board.core import etag
from board.core.deps import read, write
from board.issues import service
from board.issues.models import IssueClose, IssueCreate, IssuePatch, IssueQuery, JobIssue
from board.jobs.service import set_issue


router = APIRouter()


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


@router.get("/issues/{issue_id}/revisions")
def list_revisions(issue_id: int, request: Request):
    with read(request) as conn:
        return service.list_revisions(conn, issue_id)


@router.get("/issues/{issue_id}/revisions/{revision_id}")
def get_revision(issue_id: int, revision_id: int, request: Request):
    with read(request) as conn:
        return service.get_revision(conn, issue_id, revision_id)


@router.patch("/issues/{issue_id}")
def update_issue(issue_id: int, body: IssuePatch, request: Request, if_match: Annotated[str | None, Header()] = None):
    with write(request) as conn:
        etag.check_match(if_match, service.get_details(conn, issue_id))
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
