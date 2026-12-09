from typing import Annotated

from fastapi import APIRouter, Query, Request

from board.core.deps import read, write
from board.jobs import service
from board.jobs.models import JobCreate, JobQuery, JobRevise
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
