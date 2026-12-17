"""Measurement: what was found out about jobs, and one row of results per job."""

import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

from board.auth import context
from board.core import clock
from board.core.clock import now
from board.core.db import row_by_id
from board.core.errors import ApiError
from board.core.events import record
from board.jobs import service as jobs
from board.jobs.models import State
from board.measures.models import LABELS, GradeRecord, NoteCreate, UsageRecord
from board.projects.service import get_project

USAGE = ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens", "cost_usd")
CHECKING = ("break", "qa")  # break: the kind of the QA session before it was named so
_VERDICT = re.compile(r"MAO-BREAK \S+ (HELD|BROKEN) ")  # the summary of a run of kind break


def _actor() -> str | None:
    principal = context.current()
    return principal.name if principal else None


def _run(conn: sqlite3.Connection, run_id: int) -> sqlite3.Row:
    row = row_by_id(conn, "runs", run_id)
    if row is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"run {run_id} not found")
    return row


def add_note(conn: sqlite3.Connection, job_id: int, body: NoteCreate) -> dict:
    job = jobs.get_job(conn, job_id)
    if body.label not in LABELS[body.kind]:
        raise ApiError(400, "BAD_LABEL", f"a {body.kind} note is labelled one of: {', '.join(LABELS[body.kind])}")
    if body.kind == "verdict":
        if body.run_id is None:
            raise ApiError(400, "RUN_NEEDED", "a verdict note names the QA or break run it classifies")
        run = _run(conn, body.run_id)
        if run["job_id"] != job_id or run["kind"] not in CHECKING:
            raise ApiError(400, "WRONG_RUN", f"run {body.run_id} is not a QA or break run of job {job_id}")
        if run["kind"] == "break" and body.test is not None:
            raise ApiError(400, "TEST_ON_BREAK", "a verdict note on a break run classifies the whole run, not a test")
        if run["kind"] == "qa":
            if body.test is None:
                raise ApiError(400, "TEST_NEEDED", "a verdict note on a QA run names the failed test it classifies")
            if body.test not in _failed_tests(_first_check(conn, run["id"])):
                raise ApiError(400, "TEST_NOT_FAILED",
                               f"{body.test} did not fail in the first qa.yml check of run {run['id']}")
    elif body.run_id is not None:
        raise ApiError(400, "NO_RUN", "only a verdict note names a run")
    elif body.test is not None:
        raise ApiError(400, "NO_TEST", "only a verdict note names a test")
    note_id = conn.execute(
        "INSERT INTO notes (job_id, run_id, kind, label, text, at, actor, test) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, body.run_id, body.kind, body.label, body.text, now(), _actor(), body.test),
    ).lastrowid
    record(conn, "note", job["project_id"], job_id, f"{body.kind}: {body.label}")
    return dict(conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone())


def record_usage(conn: sqlite3.Connection, run_id: int, body: UsageRecord) -> dict:
    run = _run(conn, run_id)
    values = body.model_dump()
    conn.execute(f"UPDATE runs SET {', '.join(f'{k} = ?' for k in USAGE)} WHERE id = ?",
                 (*(values[k] for k in USAGE), run_id))
    record(conn, "usage", jobs.get_job(conn, run["job_id"])["project_id"], run["job_id"], f"run {run_id}")
    row = dict(_run(conn, run_id))
    del row["key"]
    return row


def add_grade(conn: sqlite3.Connection, job_id: int, body: GradeRecord) -> dict:
    job = jobs.get_job(conn, job_id)
    grade_id = conn.execute(
        "INSERT INTO grades (job_id, code, commit_sha, tests_commit, passed, failed, invalid, at, actor)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, body.code, body.commit_sha, body.tests_commit, body.passed, body.failed, body.invalid, now(), _actor()),
    ).lastrowid
    record(conn, "grade", job["project_id"], job_id, f"{body.code}: {body.passed}/{body.passed + body.failed}")
    return dict(conn.execute("SELECT * FROM grades WHERE id = ?", (grade_id,)).fetchone())


# --- results

def results(conn: sqlite3.Connection, project_id: str) -> list[dict]:
    """One row per job of the project, oldest first, with every measurement recorded for it."""
    get_project(conn, project_id)
    rows = conn.execute("SELECT id FROM jobs WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
    return [_result(conn, r["id"]) for r in rows]


def _result(conn: sqlite3.Connection, job_id: int) -> dict:
    job = jobs.get_details(conn, job_id)
    events, runs = job["events"], job["runs"]
    notes = [dict(r) for r in conn.execute("SELECT * FROM notes WHERE job_id = ? ORDER BY id", (job_id,))]
    implement = [r for r in runs if r["kind"] == "implement"]
    attacks = [r for r in runs if r["kind"] in CHECKING]
    on_staging = job["state"] in jobs.ON_STAGING

    final = implement[-1]["head_sha"] if on_staging and implement else None
    interventions = {
        "retried": sum(e["type"] == "queued" for e in events[1:]),
        "qa_retried": sum(e["type"] == "qa_retried" for e in events),
        "cancelled": _stops(events),
        "merged_by_person": sum(e["type"] == "staged" and e["detail"] == jobs.PERSON_MERGED for e in events),
        "noted": sum(n["kind"] == "intervention" for n in notes),
    }
    return {
        "id": job_id, "title": job["title"], "state": job["state"], "light": job["light"],
        "revises": job["revises"], "revised_by": job["revised_by"],
        "minutes": _job_minutes(events, runs),
        "commits": {"before": attacks[0]["head_sha"] if attacks else final, "final": final},
        "attacks": [_attack(conn, r, [n for n in notes if n["run_id"] == r["id"]]) for r in attacks],
        "handed_to_person": sum(e["detail"].startswith("needs a person") for e in events),
        "failed": sum(e["type"] == "failed" for e in events),
        "interventions": interventions,
        "alone": on_staging and not any(interventions.values()),
        "automatic": {t: sum(e["type"] == t for e in events) for t in ("start_retried", "resumed")},
        "usage": {kind: _usage([r for r in runs if r["kind"] == kind]) for kind in ("implement", *CHECKING)},
        "grades": _grades(conn, job_id),
        "bugs_after_staging": [n["label"] for n in notes if n["kind"] == "bug"],
        "notes": [{k: n[k] for k in ("kind", "label", "text", "run_id", "test", "at")} for n in notes],
    }


def _stops(events: list[dict]) -> int:
    """Cancellations of a queued, running or checking job: work a person stopped. Clearing away a failed job is not."""
    count, state = 0, None
    for e in events:
        if e["type"] == "cancelled" and state != "failed":
            count += 1
        if e["type"] in get_args(State):
            state = e["type"]
    return count


def _first(events: list[dict], type_: str) -> str | None:
    return next((e["at"] for e in events if e["type"] == type_), None)


def _job_minutes(events: list[dict], runs: list[dict]) -> dict:
    """How long a job waited, worked and was attacked until it reached staging; None where not known (yet)."""
    registered, started, staged = _first(events, "queued"), _first(events, "running"), _first(events, "staged")
    attacks = [r for r in runs if r["kind"] in CHECKING]
    return {
        "waiting": _minutes(registered, started),
        "working": _minutes(started, staged),
        "attacking": _minutes(attacks[0]["started_at"] if attacks else None, staged),
        "total": _minutes(registered, staged),
    }


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _minutes(start: str | None, end: str | None) -> float | None:
    if start is None or end is None:
        return None
    return round((_parse(end) - _parse(start)).total_seconds() / 60, 1)


def _attack(conn: sqlite3.Connection, run: dict, notes: list[dict]) -> dict:
    """A QA run: each test that failed in its first qa.yml check, classed by its latest verdict note.
    A break run: its verdict from the summary, classed by its first note."""
    if run["kind"] == "break":
        m = _VERDICT.match(run["summary"].strip())
        return {"run_id": run["id"], "verdict": m[1] if m else None,
                "class": next((n["label"] for n in notes), None)}
    check = _first_check(conn, run["id"])
    classes = {n["test"]: n["label"] for n in notes}  # oldest first: the latest note of a test wins
    found = [{"test": t, "class": classes.get(t)} for t in _failed_tests(check)]
    counts = {label: sum(f["class"] == label for f in found) for label in LABELS["verdict"]}
    counts["unclassified"] = sum(f["class"] is None for f in found)
    verdict = None if check is None else "HELD" if check["passed"] else "BROKEN"
    return {"run_id": run["id"], "verdict": verdict, "found": found, "counts": counts}


def _first_check(conn: sqlite3.Connection, run_id: int) -> sqlite3.Row | None:
    """The first qa.yml check of a QA run with a result: the one on the commit its session saw.
    Checks that ended in an error without a result are skipped; a re-run of one is a later check of the same commit."""
    return conn.execute("SELECT * FROM qa_checks WHERE run_id = ? AND passed IS NOT NULL ORDER BY id LIMIT 1",
                        (run_id,)).fetchone()


def _failed_tests(check: sqlite3.Row | None) -> list[str]:
    """The names of the failed tests of a check, as `failures[].test` of its qa-result.json."""
    if check is None:
        return []
    failures = json.loads(check["result"]).get("failures") or []
    names = (f.get("test") if isinstance(f, dict) else f for f in failures)
    return list(dict.fromkeys(str(n) for n in names if n is not None))


def _usage(runs: list[dict]) -> dict:
    measured = [r for r in runs if r["cost_usd"] is not None]
    total = {k: sum(r[k] for r in measured) for k in USAGE}
    total["cost_usd"] = round(total["cost_usd"], 4)
    return {**total, "sessions": len(runs), "unmeasured": len(runs) - len(measured)}


def _grades(conn: sqlite3.Connection, job_id: int) -> dict:
    """The latest grade of each kind."""
    found = {}
    for g in conn.execute("SELECT * FROM grades WHERE job_id = ? ORDER BY id", (job_id,)):
        total = g["passed"] + g["failed"]
        found[g["code"]] = {"commit": g["commit_sha"], "tests_commit": g["tests_commit"], "passed": g["passed"],
                            "failed": g["failed"], "invalid": g["invalid"],
                            "rate": round(g["passed"] / total, 3) if total else None}
    return found


# --- statistics

TIMEZONE = "Europe/Madrid"
_ZONE = ZoneInfo(TIMEZONE)
BUCKETS = {"day": 30, "week": 12, "month": 12}  # unit -> how many, the last one being the current
MINUTES = ("waiting", "working", "attacking", "total")


def _bucket_start(unit: str, day: date) -> date:
    """The local date a bucket starts on: the day itself, its Monday, or the 1st of its month."""
    if unit == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if unit == "month" else day


def _bucket_starts(unit: str, today: date) -> list[date]:
    """The starts of the buckets of a unit, oldest first, ending with the one `today` is in."""
    current = _bucket_start(unit, today)
    count = BUCKETS[unit]
    if unit == "month":
        months = current.year * 12 + current.month - 1
        return [date(m // 12, m % 12 + 1, 1) for m in range(months - count + 1, months + 1)]
    step = timedelta(weeks=1) if unit == "week" else timedelta(days=1)
    return [current - step * n for n in range(count - 1, -1, -1)]


def _empty() -> dict:
    return {"jobs": {"registered": 0, "released": 0}, "minutes": dict.fromkeys(MINUTES, 0.0),
            "usage": {kind: dict.fromkeys(USAGE, 0) for kind in ("implement", "qa")}}


def stats(conn: sqlite3.Connection, unit: str, project_id: str | None = None) -> dict:
    """Jobs registered and released, their minutes until staging and the usage of their sessions, per local day,
    week or month of a recent period, of one project or all."""
    if project_id is not None:
        get_project(conn, project_id)
    starts = _bucket_starts(unit, clock.utcnow().astimezone(_ZONE).date())
    buckets = {start: _empty() for start in starts}
    total = _empty()

    def counted(ts: str | None) -> list[dict]:
        """The bucket a timestamp falls in and the totals, or nothing when it is outside the period."""
        if ts is None:
            return []
        bucket = buckets.get(_bucket_start(unit, _parse(ts).astimezone(_ZONE).date()))
        return [] if bucket is None else [bucket, total]

    scope = "WHERE project_id = ?" if project_id is not None else ""
    params = [project_id] if project_id is not None else []
    events, runs = {}, {}
    for e in conn.execute(f"SELECT * FROM events WHERE job_id IN (SELECT id FROM jobs {scope}) ORDER BY id", params):
        events.setdefault(e["job_id"], []).append(dict(e))
    for r in conn.execute(f"SELECT * FROM runs WHERE job_id IN (SELECT id FROM jobs {scope}) ORDER BY id", params):
        runs.setdefault(r["job_id"], []).append(dict(r))
        for b in counted(r["started_at"]):
            usage = b["usage"]["qa" if r["kind"] in CHECKING else "implement"]
            for k in USAGE:
                usage[k] += r[k] or 0
    for job in conn.execute(f"SELECT id, created_at FROM jobs {scope}", params):
        job_events, job_runs = events.get(job["id"], []), runs.get(job["id"], [])
        for b in counted(job["created_at"]):
            b["jobs"]["registered"] += 1
        for b in counted(_first(job_events, "released")):
            b["jobs"]["released"] += 1
        minutes = _job_minutes(job_events, job_runs)
        for b in counted(_first(job_events, "staged")):
            for k in MINUTES:
                b["minutes"][k] += minutes[k] or 0

    for b in (*buckets.values(), total):
        b["minutes"] = {k: round(v, 1) for k, v in b["minutes"].items()}
        for usage in b["usage"].values():
            usage["cost_usd"] = round(usage["cost_usd"], 4)
    return {"unit": unit, "project_id": project_id, "timezone": TIMEZONE,
            "buckets": [{"start": start.isoformat(), **buckets[start]} for start in starts], "totals": total}
