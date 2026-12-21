"""Jobs: one piece of work, from request to release.

    queued -> running (a cloud session works) -> checking (its PR is open:
           CI, then a QA session checks it)
           -> staged (merged to staging) -> released (merged to main)
    queued / running / checking / failed -> cancelled with cancel
    failed / cancelled -> queued again with retry
    checking, stopped by a qa.yml check that ended in an error -> qa.yml again with retry_qa_check
    checking, stopped by QA tests that failed -> judged by a person with judge_qa_test: wrong (a QA session fixes the
           tests) or right (the implement session fixes the code)

Its stage is the step it is at: implement, then ci, qa (only with a QA session), merge, release (staged), done
(released). The engine sets it while checking or when failing; failed and cancelled jobs keep the step where they stopped.

Until a job is on staging its request and criteria can be amended; sessions started afterwards get the new text.
Its summary is for people only: never sent to sessions, and amendable until the job is released.

A revision is a new job that changes a staged one; it carries what the session needs to know of the original.
"""

import json
import sqlite3

from board.core.clock import now
from board.core.db import row_by_id, storable
from board.core.errors import ApiError
from board.core.pages import page
from board.core.events import of_item, record
from board.issues.service import check_link
from board.jobs.models import NEEDS_PERSON, QA_DISPUTED, QA_FAILED, JobAmend, JobCreate, JobQuery, JobRevise, QaJudgement
from board.projects.service import get_project

ACTIVE = ("running", "checking")
ON_STAGING = ("staged", "released")
AMENDABLE = ("queued", *ACTIVE, "failed")
SUMMARY_AMENDABLE = (*AMENDABLE, *ON_STAGING)  # the summary does not change the work
CANCELLABLE = ("queued", *ACTIVE, "failed")
PERSON_MERGED = "merged by someone other than the server"
STAGE_OF_STATE = {"queued": "implement", "running": "implement", "staged": "release", "released": "done"}
MAX_SUMMARY = 4000  # of the original pull request body, in a revision's request


def _job(row: sqlite3.Row) -> dict:
    return {**dict(row), "criteria": json.loads(row["criteria"]), "depends": json.loads(row["depends"]),
            "light": bool(row["light"])}


def get_job(conn: sqlite3.Connection, job_id: int) -> dict:
    row = row_by_id(conn, "jobs", job_id)
    if row is None:
        raise ApiError(404, "JOB_NOT_FOUND", f"job {job_id} not found")
    return _job(row)


def get_details(conn: sqlite3.Connection, job_id: int) -> dict:
    job = get_job(conn, job_id)
    job["runs"] = [dict(r) for r in conn.execute("SELECT * FROM runs WHERE job_id = ? ORDER BY id", (job_id,))]
    job["events"] = of_item(conn, "job", job_id)
    for run in job["runs"]:
        del run["key"]  # secret while the session works
    job["revised_by"] = [r[0] for r in conn.execute("SELECT id FROM jobs WHERE revises = ? ORDER BY id", (job_id,))]
    return job


def in_states(conn: sqlite3.Connection, project_id: str, *states: str) -> list[dict]:
    """All jobs of a project in these states, oldest first."""
    rows = conn.execute("SELECT * FROM jobs WHERE project_id = ? ORDER BY id", (project_id,))
    return [_job(r) for r in rows if r["state"] in states]


def list_jobs(conn: sqlite3.Connection, query: JobQuery) -> dict:
    where, params = "WHERE 1", []
    for column in ("project_id", "state"):
        if (value := getattr(query, column)) is not None:
            where += f" AND {column} = ?"
            params.append(value)
    if query.q:
        where += (" AND (instr(lower(title || char(10) || request || char(10) || criteria), lower(?))"
                  " OR EXISTS (SELECT 1 FROM runs WHERE job_id = jobs.id AND instr(lower(runs.summary), lower(?))))")
        params += [query.q, query.q]
    if query.issue_id is not None:
        where += " AND issue_id = ?"
        params.append(query.issue_id if storable(query.issue_id) else None)  # = NULL: an id no issue has
    return page(conn, "jobs", where, params, query, _job)


def create_job(conn: sqlite3.Connection, body: JobCreate) -> dict:
    get_project(conn, body.project_id)
    for dep in body.depends:
        get_job(conn, dep)
    if body.issue_id is not None:
        check_link(conn, body.issue_id, body.project_id)
    return _insert(conn, body)


def revise_job(conn: sqlite3.Connection, job_id: int, body: JobRevise) -> dict:
    """Queue a new job that changes job `job_id`, which must be on staging."""
    original = get_job(conn, job_id)
    if original["state"] not in ON_STAGING:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {original['state']}: only work on staging can be revised")
    project = get_project(conn, original["project_id"])
    run = conn.execute("SELECT pr, summary FROM runs WHERE job_id = ? AND kind = 'implement' ORDER BY id DESC LIMIT 1",
                       (job_id,)).fetchone()
    new = JobCreate.model_construct(  # already checked: the composed request may be longer than a typed one
        project_id=original["project_id"],
        title=body.title or f"Revise job {job_id}: {original['title']}"[:200],
        request=_revision_request(body.change, original, project["staging_branch"], run),
        criteria=body.criteria,
        depends=[],
        light=body.light,
        issue_id=original["issue_id"],
    )
    return _insert(conn, new, revises=job_id)


def _revision_request(change: str, original: dict, staging: str, run: sqlite3.Row | None) -> str:
    criteria = "\n".join(f"{i}. {c}" for i, c in enumerate(original["criteria"], 1))
    parts = [
        change,
        f"### This revises job {original['id']}: {original['title']}",
        (f"That job is already on `{staging}`, so its code is where you start. Change what is asked above, and keep "
         "everything else it does as it is."),
        f"#### Its request\n{original['request']}",
        f"#### Its conditions\n{criteria}",
    ]
    if run is not None and run["pr"] is not None:
        summary = run["summary"].strip()
        if len(summary) > MAX_SUMMARY:
            summary = summary[:MAX_SUMMARY] + " [...]"
        parts.append(f"#### Its pull request #{run['pr']}\n{summary}")
    return "\n\n".join(parts)


def _insert(conn: sqlite3.Connection, body: JobCreate, revises: int | None = None) -> dict:
    ts = now()
    job_id = conn.execute(
        "INSERT INTO jobs (project_id, title, request, summary, criteria, depends, light, revises, issue_id, state,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
        (body.project_id, body.title, body.request, body.summary, json.dumps(body.criteria, ensure_ascii=False),
         json.dumps(body.depends), body.light, revises, body.issue_id, ts, ts),
    ).lastrowid
    record(conn, "job", job_id, "queued", f"revises job {revises}" if revises else "")
    return get_job(conn, job_id)


def amend_job(conn: sqlite3.Connection, job_id: int, body: JobAmend) -> dict:
    """Change the stored request, criteria and/or summary of a job; its state stays. The request and criteria only
    of a job not yet on staging; the summary alone also of one on staging."""
    job = get_job(conn, job_id)
    if job["state"] not in (SUMMARY_AMENDABLE if body.model_fields_set == {"summary"} else AMENDABLE):
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}: only a job not yet on staging can be amended")
    new = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v != job[k]}
    if new:
        stored = {k: json.dumps(v, ensure_ascii=False) if k == "criteria" else v for k, v in new.items()}
        sets = ", ".join(f"{column} = ?" for column in stored)  # column names are model field names
        conn.execute(f"UPDATE jobs SET {sets}, updated_at = ? WHERE id = ?", (*stored.values(), now(), job_id))
        record(conn, "job", job_id, "amended", json.dumps({k: job[k] for k in new}, ensure_ascii=False))
    return get_job(conn, job_id)


def set_state(conn: sqlite3.Connection, job_id: int, state: str, detail: str = "", stage: str | None = None) -> None:
    """Move a job and record it; nothing happens if state, detail and stage are already so.
    The stage follows from the state where it can; otherwise it is `stage`, or else stays.
    A move ends any wait to try a refused start again."""
    job = get_job(conn, job_id)
    stage = STAGE_OF_STATE.get(state) or stage or job["stage"]
    if (job["state"], job["detail"], job["stage"]) == (state, detail, stage):
        return
    conn.execute("UPDATE jobs SET state = ?, detail = ?, stage = ?, start_refused_at = NULL, start_retry_at = NULL,"
                 " updated_at = ? WHERE id = ?", (state, detail, stage, now(), job_id))
    record(conn, "job", job_id, state, detail)


def _move(conn: sqlite3.Connection, job_id: int, allowed: tuple[str, ...], to: str, reason: str | None) -> dict:
    job = get_job(conn, job_id)
    if job["state"] not in allowed:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}")
    set_state(conn, job_id, to, reason or "")
    return get_job(conn, job_id)


def cancel_job(conn: sqlite3.Connection, job_id: int, reason: str | None = None) -> dict:
    return _move(conn, job_id, CANCELLABLE, "cancelled", reason)


def retry_job(conn: sqlite3.Connection, job_id: int, reason: str | None = None) -> dict:
    return _move(conn, job_id, ("failed", "cancelled"), "queued", reason)


def record_resume(conn: sqlite3.Connection, job_id: int, reason: str | None = None) -> dict:
    """Record that a session of the job, stopped by the Claude usage limit, was told to continue. The state stays."""
    job = get_job(conn, job_id)
    if job["state"] not in ACTIVE:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}: only a running or checking job is resumed")
    record(conn, "job", job_id, "resumed", reason or "")
    return get_job(conn, job_id)


def retry_qa_check(conn: sqlite3.Connection, job_id: int, reason: str | None = None) -> dict:
    """Run qa.yml again on the head of the PR after its check ended in an error, once a person fixed the cause.
    The errored check stays; a new one of the same QA session, commit and ref is started by the engine."""
    job = get_job(conn, job_id)
    check = _latest_check(conn, job)
    if check is None or check["error"] is None or check["result"] is not None:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is not stopped by a qa.yml check that ended in an error")
    if (job["state"], job["detail"]) != ("checking", f"{NEEDS_PERSON}: {check['error']}"):
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}: {job['detail']}")
    conn.execute("INSERT INTO qa_checks (run_id, sha, ref, started_at) VALUES (?, ?, ?, ?)",
                 (check["run_id"], check["sha"], check["ref"], now()))
    record(conn, "job", job_id, "qa_retried", reason or "")
    return get_job(conn, job_id)


def judge_qa_test(conn: sqlite3.Connection, job_id: int, body: QaJudgement) -> dict:
    """A person's judgement of the QA tests that failed on the head of the PR, waiting for a fix or disputed. It applies
    to that head; the engine acts on it: wrong starts a QA session that fixes the tests, right tells the implement
    session to fix the code."""
    job = get_job(conn, job_id)
    check = _latest_check(conn, job)
    if check is None or check["passed"] != 0 or check["judgement"] is not None:
        raise ApiError(409, "WRONG_STATE", f"job {job_id} has no failed qa.yml check on its head to judge")
    if (job["state"], job["detail"]) not in (("checking", QA_FAILED), ("checking", f"{NEEDS_PERSON}: {QA_DISPUTED}")):
        raise ApiError(409, "WRONG_STATE", f"job {job_id} is {job['state']}: {job['detail']}")
    judgement = "wrong" if body.wrong else "right"
    conn.execute("UPDATE qa_checks SET judgement = ?, judge_reason = ? WHERE id = ?", (judgement, body.reason, check["id"]))
    record(conn, "job", job_id, "qa_judged", f"{judgement}: {body.reason}")
    return get_job(conn, job_id)


def _latest_check(conn: sqlite3.Connection, job: dict) -> sqlite3.Row | None:
    """The latest qa.yml check of the job's current QA session on the head of its PR."""
    run = conn.execute("SELECT id, head_sha FROM runs WHERE job_id = ? AND kind = 'implement' ORDER BY id DESC LIMIT 1",
                       (job["id"],)).fetchone()
    if run is None:
        return None
    return conn.execute(
        "SELECT * FROM qa_checks WHERE sha = ? AND run_id = (SELECT MAX(id) FROM runs WHERE job_id = ? AND kind = 'qa'"
        " AND id > ?) ORDER BY id DESC LIMIT 1", (run["head_sha"], job["id"], run["id"])).fetchone()


def set_issue(conn: sqlite3.Connection, job_id: int, issue_id: int | None) -> dict:
    """Link a job to an issue, or unlink it with None."""
    job = get_job(conn, job_id)
    if issue_id is not None:
        check_link(conn, issue_id, job["project_id"])
    if job["issue_id"] != issue_id:
        conn.execute("UPDATE jobs SET issue_id = ?, updated_at = ? WHERE id = ?", (issue_id, now(), job_id))
        record(conn, "job", job_id, "issue_set", f"issue {issue_id}" if issue_id else "no issue")
    return get_job(conn, job_id)
