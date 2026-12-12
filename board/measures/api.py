from typing import Annotated

from fastapi import APIRouter, Query, Request

from board.core.deps import read, write
from board.measures import service
from board.measures.models import GradeRecord, NoteCreate, StatsQuery, UsageRecord

router = APIRouter()


@router.post("/jobs/{job_id}/notes", status_code=201)
def add_note(job_id: int, body: NoteCreate, request: Request):
    with write(request) as conn:
        return service.add_note(conn, job_id, body)


@router.post("/jobs/{job_id}/grades", status_code=201)
def add_grade(job_id: int, body: GradeRecord, request: Request):
    with write(request) as conn:
        return service.add_grade(conn, job_id, body)


@router.put("/runs/{run_id}/usage")
def record_usage(run_id: int, body: UsageRecord, request: Request):
    with write(request) as conn:
        return service.record_usage(conn, run_id, body)


@router.get("/projects/{project_id}/results")
def results(project_id: str, request: Request):
    with read(request) as conn:
        return service.results(conn, project_id)


@router.get("/stats")
def stats(query: Annotated[StatsQuery, Query()], request: Request):
    with read(request) as conn:
        return service.stats(conn, query.unit, query.project_id)
