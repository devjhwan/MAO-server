"""Moves jobs forward. `tick` compares every job with GitHub and takes the next step.

GitHub is the source of truth: a webhook only makes the next tick come sooner, so a
missed or repeated webhook changes nothing. One server process runs one tick at a time.
"""

import json
import logging
import secrets
import sqlite3
import zipfile
from datetime import datetime, timedelta
from typing import NoReturn

import httpx

from board.core import clock, config
from board.core.db import Database
from board.core.events import record
from board.flow import qa
from board.flow.github import GitHub
from board.flow.prompt import STUCK, gets_qa, job_text, qa_fix_text, qa_text
from board.flow.qa import NeedsPerson
from board.flow.routines import Routines, StartRefused, StartUnknown
from board.jobs import service as jobs
from board.jobs.models import QA_DISPUTED, QA_FAILED
from board.projects.service import list_projects

log = logging.getLogger("mao")
# The checks themselves, the secret scan's config and the main session's instructions: a person must look before these merge.
PROTECTED_DIRS = (".github/", ".claude/")
PROTECTED_FILES = frozenset({".gitleaksignore", ".gitleaks.toml"})
MAX_ATTACKS = 3  # QA sessions per implement session
QA_WAITING = "a QA session is checking it"
QA_RUNNING = "the QA tests are running"
RUN_FOUND_MINUTES = 10  # after starting qa.yml, by when its run must show up
RUN_CLOCK_SKEW = timedelta(minutes=1)  # a run created this much before qa.yml was started still counts as its run
START_RETRY = timedelta(minutes=10)  # after a start refused for a passing reason, unless it said when
QA_LANDED = ("qa_merged", "qa_no_branch", "qa_needs_person")  # events that end the landing of a job's QA tests


class Engine:
    def __init__(self, db: Database, github: GitHub, routines: Routines) -> None:
        self.db, self.github, self.routines = db, github, routines

    def tick(self) -> None:
        with self.db.transaction() as conn:
            projects = list_projects(conn)
        for project in projects:
            for step in (self._sync_active, self._land_qa, self._release, self._start_next):
                try:
                    step(project)
                except Exception:  # one project's trouble must not stop the others
                    log.exception("%s failed for project %s", step.__name__, project["id"])

    def _jobs(self, project: dict, *states: str) -> list[dict]:
        with self.db.transaction() as conn:
            return jobs.in_states(conn, project["id"], *states)

    def _set(self, job: dict, state: str, detail: str = "") -> None:
        with self.db.transaction(write=True) as conn:
            jobs.set_state(conn, job["id"], state, detail)

    def _set_active(self, job: dict, state: str, detail: str = "", stage: str | None = None) -> None:
        """Like _set, unless the job was cancelled meanwhile. `stage`: see jobs.set_state."""
        with self.db.transaction(write=True) as conn:
            if jobs.get_job(conn, job["id"])["state"] in jobs.ACTIVE:
                jobs.set_state(conn, job["id"], state, detail, stage)

    # --- queued -> running

    def _start_next(self, project: dict) -> None:
        token = config.routine_token(project["id"])
        if token is None:
            log.warning("project %s has no routine token", project["id"])
            return
        with self.db.transaction(write=True) as conn:
            _fail_late_starts(conn, project)
            job = _claim(conn, project)
            if job is None:
                return
            if job["start_refused_at"] is not None:
                record(conn, "job", job["id"], "start_retried", job["detail"])
            branch = new_branch(job)
            run_id = conn.execute("INSERT INTO runs (job_id, branch, started_at) VALUES (?, ?, ?)",
                                  (job["id"], branch, clock.now())).lastrowid
            jobs.set_state(conn, job["id"], "running")
            event_id = conn.execute("SELECT MAX(id) FROM events WHERE item_type = 'job' AND item_id = ?",
                                    (str(job["id"]),)).fetchone()[0]
        # Recorded as running first: a crash here can never start the job twice.
        try:
            url = self.routines.fire(project["routine_id"], token, job_text(job, project, branch))
        except StartRefused as exc:
            if exc.retry:
                self._wait_to_start(job, run_id, event_id, exc)
            else:
                self._set_active(job, "failed", str(exc))
        except StartUnknown as exc:
            # A session may be running, so keep waiting for its PR until the timeout.
            self._set_active(job, "running", f"start not confirmed: {exc}")
        else:
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE runs SET session_url = ? WHERE id = ?", (url, run_id))

    def _wait_to_start(self, job: dict, run_id: int, event_id: int, refused: StartRefused) -> None:
        """Undo an attempt that started nothing, and leave the job queued until it is tried again."""
        now = clock.utcnow()
        first = job["start_refused_at"] or clock.fmt_time(now)
        retry_at = refused.retry_at or now + START_RETRY
        with self.db.transaction(write=True) as conn:
            conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            conn.execute("DELETE FROM events WHERE id = ?", (event_id,))  # its running
            if jobs.get_job(conn, job["id"])["state"] != "running":
                return  # cancelled meanwhile
            conn.execute("UPDATE jobs SET state = 'queued', detail = ?, start_refused_at = ?, start_retry_at = ?,"
                         " updated_at = ? WHERE id = ?",
                         (str(refused), first, clock.fmt_time(retry_at), clock.fmt_time(now), job["id"]))

    # --- running / checking -> staged

    def _sync_active(self, project: dict) -> None:
        for job in self._jobs(project, *jobs.ACTIVE):
            self._sync(project, job)

    def _sync(self, project: dict, job: dict) -> None:
        repo = project["repo"]
        with self.db.transaction() as conn:
            run = _runs(conn, job, "implement")[-1]
        pr = self.github.find_pr(repo, run["branch"], project["staging_branch"])
        if pr is None:
            if self._stalled(project, job, None):
                self._set_active(job, "failed", "no pull request in time")
            return
        sha, body = pr["head"]["sha"], pr["body"] or ""
        with self.db.transaction(write=True) as conn:
            conn.execute("UPDATE runs SET pr = ?, head_sha = ?, summary = ? WHERE id = ?", (pr["number"], sha, body, run["id"]))

        if pr["merged_at"]:  # the server marks its own merges staged at once, so a person merged this one
            self._set(job, "staged", jobs.PERSON_MERGED)
        elif pr["state"] == "closed":
            self._set_active(job, "failed", "the pull request was closed")
        elif pr["title"].startswith(STUCK):
            self.github.update_pr(repo, pr["number"], state="closed")
            self._set_active(job, "failed", f"stuck: {body}")
        else:
            self._try_merge(project, job, run, pr)

    def _try_merge(self, project: dict, job: dict, run: sqlite3.Row, pr: dict) -> None:
        repo, number, sha = project["repo"], pr["number"], pr["head"]["sha"]
        stage = "ci"
        try:
            waiting = self._waiting_for(project, pr)
            if not waiting and gets_qa(job, project):
                stage, waiting = "qa", self._qa(project, job, run, pr)
        except NeedsPerson as exc:  # no timeout: a person merges or closes it
            self._set_active(job, "checking", f"{jobs.NEEDS_PERSON}: {exc}", exc.stage)
            return
        if not waiting:
            stage = "merge"
            with self.db.transaction() as conn:
                if jobs.get_job(conn, job["id"])["state"] not in jobs.ACTIVE:
                    return  # cancelled meanwhile
            try:
                self.github.merge_pr(repo, number, sha)
            except httpx.HTTPStatusError as exc:  # conflict, or new commits since the checks
                waiting = f"GitHub refused the merge ({exc.response.status_code})"
            else:
                self._set(job, "staged")  # even if cancelled this instant: it is on staging
                return
        if self._stalled(project, job, pr):
            self._set_active(job, "failed", f"not ready in time: {waiting}", stage)
        else:
            self._set_active(job, "checking", waiting, stage)

    def _stalled(self, project: dict, job: dict, pr: dict | None) -> bool:
        """No progress for JOB_TIMEOUT_HOURS. Progress: the start of the job's latest run of any kind, its latest
        `resumed` event and the commit time of the PR head (ignored when GitHub cannot tell it)."""
        since = clock.utcnow() - timedelta(hours=config.JOB_TIMEOUT_HOURS)
        with self.db.transaction() as conn:
            started = conn.execute("SELECT started_at FROM runs WHERE job_id = ?", (job["id"],)).fetchall()
            resumed = conn.execute("SELECT at FROM events WHERE item_type = 'job' AND item_id = ? AND action = 'resumed'",
                                   (str(job["id"]),)).fetchall()
        if any(_parse(r[0]) >= since for r in started + resumed):
            return False
        if pr is None:
            return True
        try:
            committed = _parse(self.github.commit_time(project["repo"], pr["head"]["sha"]))
        except (httpx.HTTPError, KeyError, TypeError, AttributeError, ValueError):
            return True
        return committed < since

    def _waiting_for(self, project: dict, pr: dict) -> str:
        if pr["draft"]:
            return "the pull request is a draft"
        results = {name: self.github.check(project["repo"], pr["head"]["sha"], name) for name in project["checks"]}
        waiting = ", ".join(f"{name}: {result}" for name, result in results.items() if result != "success")
        if not waiting:
            protected = [f for f in self.github.changed_files(project["repo"], pr["number"]) if _protected(f)]
            if protected:
                raise NeedsPerson(f"changes {', '.join(protected)}")
        return waiting

    def _qa(self, project: dict, job: dict, run: sqlite3.Row, pr: dict) -> str:
        """QA of the PR, whose checks pass. Returns what is being waited for, "" when it may merge."""
        if config.QA_REPO is None:
            raise NeedsPerson("MAO_QA_REPO is not set")
        repo, head = project["repo"], pr["head"]["sha"]
        with self.db.transaction() as conn:
            sessions = [r for r in _runs(conn, job, "qa") if r["id"] > run["id"]]
        if not sessions:
            return self._start_qa(project, job, pr)
        last = sessions[-1]
        done = qa.find_done(self.github.comments(repo, pr["number"]), last["key"])
        if done is None:
            if _timed_out(last, config.QA_TIMEOUT_HOURS):
                raise NeedsPerson("the QA session did not say it was done")
            return QA_WAITING
        with self.db.transaction(write=True) as conn:
            conn.execute("UPDATE runs SET summary = ? WHERE id = ?", (done.text, last["id"]))
            checks = conn.execute("SELECT * FROM qa_checks WHERE run_id = ? ORDER BY id", (last["id"],)).fetchall()
        if head != done.sha and not any(c["passed"] == 0 for c in checks):  # not a fix for a failed QA run
            if len(sessions) >= MAX_ATTACKS:
                raise NeedsPerson("it kept changing during the QA sessions")
            return self._start_qa(project, job, pr)
        return self._qa_check(project, job, last, pr, checks)

    def _qa_check(self, project: dict, job: dict, session: sqlite3.Row, pr: dict, checks: list[sqlite3.Row]) -> str:
        """Run the QA session's tests with qa.yml on the head of the PR."""
        qa_repo, head = config.QA_REPO, pr["head"]["sha"]
        check = next((c for c in reversed(checks) if c["sha"] == head), None)
        if check is None:
            if checks:  # a fix: the same tests again
                ref = checks[0]["ref"]
            else:
                ref = qa.branch(job) if self.github.branch_exists(qa_repo, qa.branch(job)) else "main"
            with self.db.transaction(write=True) as conn:
                check_id = conn.execute("INSERT INTO qa_checks (run_id, sha, ref, started_at) VALUES (?, ?, ?, ?)",
                                        (session["id"], head, ref, clock.now())).lastrowid
            check = {"id": check_id, "ref": ref, "dispatched_at": None}
        if check["dispatched_at"] is None:  # new, or a re-run a person asked for
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE qa_checks SET dispatched_at = ? WHERE id = ?", (clock.now(), check["id"]))
            # Recorded first: a crash here never starts it twice.
            try:
                self.github.dispatch(qa_repo, qa.WORKFLOW, check["ref"], {"project": project["id"], "sha": head})
            except httpx.HTTPError as exc:
                self._qa_error(check["id"], f"could not start {qa.WORKFLOW}: {exc}")
            return QA_RUNNING
        if check["error"]:
            raise NeedsPerson(check["error"])
        if check["passed"] is not None:
            return "" if check["passed"] else self._qa_failed(project, job, pr, check)

        dispatched = _parse(check["dispatched_at"])
        found = self.github.find_run(qa_repo, qa.WORKFLOW, qa.run_name(project, head))
        if found is not None and _parse(found["created_at"]) < dispatched - RUN_CLOCK_SKEW:
            found = None  # the run of an earlier check of this commit, not of this one
        if found is None:
            if clock.utcnow() - dispatched > timedelta(minutes=RUN_FOUND_MINUTES):
                self._qa_error(check["id"], f"no {qa.WORKFLOW} run named {qa.run_name(project, head)}")
            return QA_RUNNING
        if found["status"] != "completed":
            return QA_RUNNING
        try:
            result = self.github.read_artifact(qa_repo, found["id"], qa.ARTIFACT, qa.RESULT)
            if result is None:
                raise ValueError(f"no {qa.ARTIFACT} artifact")
            passed = qa.check_result(result, project, head)
        except (ValueError, KeyError, zipfile.BadZipFile, httpx.HTTPError) as exc:
            self._qa_error(check["id"], f"cannot read the result of {found['html_url']}: {exc}")
        self.github.comment(project["repo"], pr["number"], qa.result_comment(result, found["html_url"]))
        with self.db.transaction(write=True) as conn:
            conn.execute("UPDATE qa_checks SET url = ?, passed = ?, result = ? WHERE id = ?",
                         (found["html_url"], passed, json.dumps(result, ensure_ascii=False), check["id"]))
        return "" if passed else self._qa_failed(project, job, pr, check)

    def _qa_failed(self, project: dict, job: dict, pr: dict, check: sqlite3.Row) -> str:
        """The QA tests of `check` failed on the head. If a person judged them wrong, a QA session fixes them;
        otherwise wait for a fix, unless the implement session says a test is wrong and no person judged that head."""
        if check["judgement"] == "wrong":
            return self._start_qa(project, job, pr, fix=check)
        repo, number, head = project["repo"], pr["number"], pr["head"]["sha"]
        comments = self.github.comments(repo, number)
        if check["judgement"] == "right" and not qa.find_judged(comments, head):
            self.github.comment(repo, number, qa.judged_comment(head, check["judge_reason"]))
        with self.db.transaction() as conn:
            judged = conn.execute("SELECT 1 FROM qa_checks c JOIN runs r ON r.id = c.run_id WHERE r.job_id = ?"
                                  " AND c.sha = ? AND c.judgement IS NOT NULL", (job["id"], head)).fetchone()
        if not judged and qa.find_dispute(comments, head):
            raise NeedsPerson(QA_DISPUTED, "qa")
        return QA_FAILED

    def _qa_error(self, check_id: int, error: str) -> NoReturn:
        with self.db.transaction(write=True) as conn:
            conn.execute("UPDATE qa_checks SET error = ? WHERE id = ?", (error, check_id))
        raise NeedsPerson(error)

    def _start_qa(self, project: dict, job: dict, pr: dict, fix: sqlite3.Row | None = None) -> str:
        """A new QA session on the head; with `fix`, one that fixes the tests of that check a person judged wrong."""
        token = config.routine_token(project["id"])
        if token is None:
            return "no routine token to start the QA session with"
        key = secrets.token_hex(8)
        with self.db.transaction(write=True) as conn:
            job = jobs.get_job(conn, job["id"])  # as stored now: it may have been amended during this tick
            run_id = conn.execute(
                "INSERT INTO runs (job_id, kind, key, branch, pr, head_sha, started_at) VALUES (?, 'qa', ?, ?, ?, ?, ?)",
                (job["id"], key, pr["head"]["ref"], pr["number"], pr["head"]["sha"], clock.now()),
            ).lastrowid
        try:
            text = qa_text(job, project, pr, key) if fix is None else qa_fix_text(
                job, project, pr, key, json.loads(fix["result"]), fix["judge_reason"])
            url = self.routines.fire(project["routine_id"], token, text)
        except StartRefused as exc:  # surely not running: the next tick tries again
            with self.db.transaction(write=True) as conn:
                conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            return f"could not start the QA session: {exc}"
        except StartUnknown:
            pass  # wait for it to say it is done
        else:
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE runs SET session_url = ? WHERE id = ?", (url, run_id))
        return QA_WAITING

    # --- QA tests of staged jobs -> main of the QA repository

    def _land_qa(self, project: dict) -> None:
        """Merge the QA tests of each job on staging into the QA repository's main, once its `test` check passes."""
        qa_repo = config.QA_REPO
        if qa_repo is None:
            return
        with self.db.transaction() as conn:
            waiting = [j for j in jobs.in_states(conn, project["id"], *jobs.ON_STAGING)
                       if _runs(conn, j, "qa") and not conn.execute(
                           f"SELECT 1 FROM events WHERE item_type = 'job' AND item_id = ?"
                           f" AND action IN ({', '.join('?' * len(QA_LANDED))})", (str(j["id"]), *QA_LANDED)).fetchone()]
        for job in waiting:
            branch = qa.branch(job)
            pr = self.github.find_pr(qa_repo, branch, "main")
            if pr is None:
                if not self.github.branch_exists(qa_repo, branch):
                    self._event(job, "qa_no_branch", f"no branch {branch} in {qa_repo}")
                    continue
                pr = self.github.create_pr(qa_repo, branch, "main", f"QA tests of {project['id']} job {job['id']}",
                                           f"QA tests of job {job['id']} of {project['repo']}: {job['title']}")
                self._event(job, "qa_pr_opened", pr["html_url"])
            if pr["merged_at"]:
                self.github.delete_branch(qa_repo, branch)
                self._event(job, "qa_merged", pr["html_url"])
            elif pr["state"] == "closed":
                self._event(job, "qa_needs_person", f"{pr['html_url']} was closed")
            elif self.github.get_pr(qa_repo, pr["number"])["mergeable"] is False:
                self._event(job, "qa_needs_person", f"{pr['html_url']} conflicts with main")
            elif (result := self.github.check(qa_repo, pr["head"]["sha"], "test")) == "failure":
                self._event(job, "qa_needs_person", f"the test check of {pr['html_url']} failed")
            elif result == "success":
                try:
                    self.github.merge_pr(qa_repo, pr["number"], pr["head"]["sha"])
                except httpx.HTTPStatusError as exc:
                    self._event(job, "qa_needs_person",
                                f"GitHub refused to merge {pr['html_url']} ({exc.response.status_code})")
                else:
                    self.github.delete_branch(qa_repo, branch)
                    self._event(job, "qa_merged", pr["html_url"])

    def _event(self, job: dict, action: str, detail: str) -> None:
        with self.db.transaction(write=True) as conn:
            record(conn, "job", job["id"], action, detail)

    # --- staged -> released

    def _release(self, project: dict) -> None:
        """Keep a PR from staging to main open for staged work. Only a person merges it."""
        staged = self._jobs(project, "staged")
        repo, staging, main = project["repo"], project["staging_branch"], project["main_branch"]
        for number in {j["release_pr"] for j in staged} - {None}:
            if self.github.get_pr(repo, number)["merged_at"]:
                for job in staged:
                    if job["release_pr"] == number:
                        self._set(job, "released")

        new = [j for j in staged if j["release_pr"] is None]
        if not new:
            return
        if self.github.compare(repo, main, staging)["ahead_by"] == 0:  # already on main
            for job in new:
                self._set(job, "released")
            return
        pr = self.github.find_pr(repo, staging, main, state="open")
        if pr is None:
            pr = self.github.create_pr(repo, staging, main, f"Release {staging} to {main}", _release_body(new))
        else:
            listed = [j for j in staged if j["release_pr"] in (None, pr["number"])]
            self.github.update_pr(repo, pr["number"], body=_release_body(listed))
        with self.db.transaction(write=True) as conn:
            for job in new:
                conn.execute("UPDATE jobs SET release_pr = ? WHERE id = ?", (pr["number"], job["id"]))


def new_branch(job: dict) -> str:
    # Random, because ids start from 1 again in a new DB and old merged PRs must not look like new work.
    return f"claude/job-{job['id']}-{secrets.token_hex(4)}"


def _claim(conn: sqlite3.Connection, project: dict) -> dict | None:
    """The oldest queued job that may start now. While it waits to be tried again, no job starts."""
    if jobs.in_states(conn, project["id"], *jobs.ACTIVE):
        return None
    for job in jobs.in_states(conn, project["id"], "queued"):
        if all(jobs.get_job(conn, d)["state"] in ("staged", "released") for d in job["depends"]):
            waiting = job["start_retry_at"] is not None and _parse(job["start_retry_at"]) > clock.utcnow()
            return None if waiting else job
    return None


def _fail_late_starts(conn: sqlite3.Connection, project: dict) -> None:
    """Queued jobs whose start was first refused longer ago than the job timeout fail with the last reason."""
    for job in jobs.in_states(conn, project["id"], "queued"):
        refused_at = job["start_refused_at"]
        if refused_at is not None and clock.utcnow() - _parse(refused_at) > timedelta(hours=config.JOB_TIMEOUT_HOURS):
            jobs.set_state(conn, job["id"], "failed", job["detail"])


def _runs(conn: sqlite3.Connection, job: dict, kind: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM runs WHERE job_id = ? AND kind = ? ORDER BY id", (job["id"], kind)).fetchall()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _timed_out(run: sqlite3.Row, hours: float) -> bool:
    return clock.utcnow() - _parse(run["started_at"]) > timedelta(hours=hours)


def _release_body(staged: list[dict]) -> str:
    return "\n".join(["Jobs on staging, ready for you to release:", "", *(f"- Job {j['id']}: {j['title']}" for j in staged)])


def _protected(path: str) -> bool:
    return path.startswith(PROTECTED_DIRS) or path in PROTECTED_FILES
