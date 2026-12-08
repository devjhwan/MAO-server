"""Jobs: one piece of work, from request to release.

    queued -> running (a cloud session works) -> checking (its PR is open:
           CI, then another session tries to break it)
           -> staged (merged to staging) -> released (merged to main)
    failed / cancelled -> queued again with retry
"""

import json
import sqlite3

from board.core.clock import now
from board.core.errors import ApiError
from board.core.events import record
from board.jobs.models import JobCreate, JobQuery
from board.projects.service import get_project

ACTIVE = ("running", "checking")


def _job(row: sqlite3.Row) -> dict:
    return {**dict(row), "criteria": json.loads(row["criteria"]), "depends": json.loads(row["depends"]),
            "light": bool(row["light"])}


def get_job(conn: sqlite3.Connection, job_id: int) -> dict:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ApiError(404, "JOB_NOT_FOUND", f"job {job_id} not found")
    return _job(row)


def get_details(conn: sqlite3.Connection, job_id: int) -> dict:
    job = get_job(conn, job_id)
    for key in ("runs", "events"):
        job[key] = [dict(r) for r in conn.execute(f"SELECT * FROM {key} WHERE job_id = ? ORDER BY id", (job_id,))]
    for run in job["runs"]:
        del run["key"]  # secret while the session works
    return job


def in_states(conn: sqlite3.Connection, project_id: str, *states: str) -> list[dict]:
    """All jobs of a project in these states, oldest first."""
    rows = conn.execute("SELECT * FROM jobs WHERE project_id = ? ORDER BY id", (project_id,))
    return [_job(r) for r in rows if r["state"] in states]


def list_jobs(conn: sqlite3.Connection, query: JobQuery) -> list[dict]:
    sql, params = "SELECT * FROM jobs WHERE 1", []
    for column in ("project_id", "state"):
        if (value := getattr(query, column)) is not None:
            sql += f" AND {column} = ?"
            params.append(value)
    if query.q:
        sql += (" AND (instr(lower(title || char(10) || request || char(10) || criteria), lower(?))"
                " OR EXISTS (SELECT 1 FROM runs WHERE job_id = jobs.id AND instr(lower(summary), lower(?))))")
        params += [query.q, query.q]
    return [_job(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", [*params, query.limit])]


def create_job(conn: sqlite3.Connection, body: JobCreate) -> dict:
    get_project(conn, body.project_id)
    for dep in body.depends:
        get_job(conn, dep)
    ts = now()
    job_id = conn.execute(
        "INSERT INTO jobs (project_id, title, request, criteria, depends, light, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
        (body.project_id, body.title, body.request, json.dumps(body.criteria, ensure_ascii=False),
         json.dumps(body.depends), body.light, ts, ts),
    ).lastrowid
    record(conn, "queued", body.project_id, job_id)
    return get_job(conn, job_id)


def set_state(conn: sqlite3.Connection, job_id: int, state: str, detail: str = "") -> None:
    """Move a job and record it; nothing happens if state and detail are already so."""
    job = get_job(conn, job_id)
    if (job["state"], job["detail"]) == (state, detail):
        return
    conn.execute("UPDATE jobs SET state = ?, detail = ?, updated_at = ? WHERE id = ?", (state, detail, now(), job_id))
    record(conn, state, job["project_id"], job_id, detail)


def _move(conn: sqlite3.Connection, job_id: int, allowed: tuple[str, ...], to: str) -> dict:
    job = get_job(conn, job_id)
    if job["state"] not in allowed:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}")
    set_state(conn, job_id, to)
    return get_job(conn, job_id)


def cancel_job(conn: sqlite3.Connection, job_id: int) -> dict:
    return _move(conn, job_id, ("queued", *ACTIVE), "cancelled")


def retry_job(conn: sqlite3.Connection, job_id: int) -> dict:
    return _move(conn, job_id, ("failed", "cancelled"), "queued")
