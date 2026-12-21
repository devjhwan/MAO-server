from typing import Annotated

from fastapi import APIRouter, Header, Query, Request

from board.core import etag
from board.core.deps import read, write
from board.jobs import service
from board.jobs.models import JobAmend, JobCreate, JobQuery, JobRevise, QaJudgement
from board.measures.models import Reason

router = APIRouter()


@router.post("/jobs", status_code=201)
def create_job(body: JobCreate, request: Request):
    with write(request) as conn:
        job = service.create_job(conn, body)
    request.app.state.worker.wake()
    return job


@router.post("/jobs/{job_id}/revise", status_code=201)
def revise_job(job_id: int, body: JobRevise, request: Request):
    with write(request) as conn:
        job = service.revise_job(conn, job_id, body)
    request.app.state.worker.wake()
    return job


@router.get("/jobs")
def list_jobs(query: Annotated[JobQuery, Query()], request: Request):
    with read(request) as conn:
        return service.list_jobs(conn, query)


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request):
    with read(request) as conn:
        return service.get_details(conn, job_id)


@router.patch("/jobs/{job_id}")
def amend_job(job_id: int, body: JobAmend, request: Request, if_match: Annotated[str | None, Header()] = None):
    with write(request) as conn:
        etag.check_match(if_match, service.get_details(conn, job_id))
        return service.amend_job(conn, job_id, body)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, request: Request, body: Reason | None = None):
    with write(request) as conn:
        job = service.cancel_job(conn, job_id, body and body.reason)
    request.app.state.worker.wake()
    return job


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int, request: Request, body: Reason | None = None):
    with write(request) as conn:
        job = service.retry_job(conn, job_id, body and body.reason)
    request.app.state.worker.wake()
    return job


@router.post("/jobs/{job_id}/qa-check/retry")
def retry_qa_check(job_id: int, request: Request, body: Reason | None = None):
    with write(request) as conn:
        job = service.retry_qa_check(conn, job_id, body and body.reason)
    request.app.state.worker.wake()
    return job


@router.post("/jobs/{job_id}/qa-test/judge")
def judge_qa_test(job_id: int, body: QaJudgement, request: Request):
    with write(request) as conn:
        job = service.judge_qa_test(conn, job_id, body)
    request.app.state.worker.wake()
    return job


@router.post("/jobs/{job_id}/resumed")
def record_resume(job_id: int, request: Request, body: Reason | None = None):
    with write(request) as conn:
        return service.record_resume(conn, job_id, body and body.reason)
