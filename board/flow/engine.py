"""Moves jobs forward. `tick` compares every job with GitHub and takes the next step.

GitHub is the source of truth: a webhook only makes the next tick come sooner, so a
missed or repeated webhook changes nothing. One server process runs one tick at a time.
"""

import logging
import secrets
import sqlite3
from datetime import datetime, timedelta

import httpx

from board.core import clock, config
from board.core.db import Database
from board.flow.attack import NeedsPerson, check_fixed, find_verdict
from board.flow.github import GitHub
from board.flow.prompt import STUCK, break_text, job_text
from board.flow.routines import Routines, StartRefused, StartUnknown
from board.jobs import service as jobs
from board.projects.service import list_projects

log = logging.getLogger("mao")
PROTECTED = ".github/"  # the checks themselves: a person must look before these merge
MAX_ATTACKS = 3


class Engine:
    def __init__(self, db: Database, github: GitHub, routines: Routines) -> None:
        self.db, self.github, self.routines = db, github, routines

    def tick(self) -> None:
        with self.db.transaction() as conn:
            projects = list_projects(conn)
        try:  # a new project's invitation to the Claude account: the server is that account
            for repo in self.github.accept_invitations({p["repo"].lower() for p in projects}):
                log.info("accepted the invitation to %s", repo)
        except Exception:
            log.exception("could not accept invitations")
        for project in projects:
            for step in (self._sync_active, self._release, self._start_next):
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

    def _set_active(self, job: dict, state: str, detail: str = "") -> None:
        """Like _set, unless the job was cancelled meanwhile."""
        with self.db.transaction(write=True) as conn:
            if jobs.get_job(conn, job["id"])["state"] in jobs.ACTIVE:
                jobs.set_state(conn, job["id"], state, detail)

    # --- queued -> running

    def _start_next(self, project: dict) -> None:
        token = config.routine_token(project["id"])
        if token is None:
            log.warning("project %s has no routine token", project["id"])
            return
        with self.db.transaction(write=True) as conn:
            job = _claim(conn, project)
            if job is None:
                return
            branch = new_branch(job)
            run_id = conn.execute("INSERT INTO runs (job_id, branch, started_at) VALUES (?, ?, ?)",
                                  (job["id"], branch, clock.now())).lastrowid
            jobs.set_state(conn, job["id"], "running")
        # Recorded as running first: a crash here can never start the job twice.
        try:
            url = self.routines.fire(project["routine_id"], token, job_text(job, project, branch))
        except StartRefused as exc:
            self._set_active(job, "failed", str(exc))
        except StartUnknown as exc:
            # A session may be running, so keep waiting for its PR until the timeout.
            self._set_active(job, "running", f"start not confirmed: {exc}")
        else:
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE runs SET session_url = ? WHERE id = ?", (url, run_id))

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
            if _timed_out(run, config.JOB_TIMEOUT_HOURS):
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
        try:
            waiting = self._waiting_for(project, pr) or self._attack(project, job, run, pr)
        except NeedsPerson as exc:  # no timeout: a person merges or closes it
            self._set_active(job, "checking", f"needs a person to merge: {exc}")
            return
        if not waiting:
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
        if _timed_out(run, config.JOB_TIMEOUT_HOURS):
            self._set_active(job, "failed", f"not ready in time: {waiting}")
        else:
            self._set_active(job, "checking", waiting)

    def _waiting_for(self, project: dict, pr: dict) -> str:
        if pr["draft"]:
            return "the pull request is a draft"
        results = {name: self.github.check(project["repo"], pr["head"]["sha"], name) for name in project["checks"]}
        waiting = ", ".join(f"{name}: {result}" for name, result in results.items() if result != "success")
        if not waiting:
            protected = [f for f in self.github.changed_files(project["repo"], pr["number"]) if f.startswith(PROTECTED)]
            if protected:
                raise NeedsPerson(f"changes {', '.join(protected)}")
        return waiting

    def _attack(self, project: dict, job: dict, run: sqlite3.Row, pr: dict) -> str:
        """Have another session try to break the PR. Returns what is being waited for, "" when it may merge."""
        if job["light"]:
            return ""
        repo, head = project["repo"], pr["head"]["sha"]
        with self.db.transaction() as conn:
            attacks = [r for r in _runs(conn, job, "break") if r["id"] > run["id"]]
        if attacks:
            last = attacks[-1]
            verdict = find_verdict(self.github.comments(repo, pr["number"]), last["key"])
            if verdict is None:
                if _timed_out(last, config.BREAK_TIMEOUT_HOURS):
                    raise NeedsPerson("the attacking session gave no verdict")
                return "another session is trying to break it"
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE runs SET summary = ? WHERE id = ?", (verdict.text, last["id"]))
            if verdict.broken:
                check_fixed(self.github, repo, last["head_sha"], verdict.sha, head)
                return ""
            if head == verdict.sha == last["head_sha"]:
                return ""
            if len(attacks) >= MAX_ATTACKS:
                raise NeedsPerson("it kept changing while it was attacked")
        return self._start_attack(project, job, pr)

    def _start_attack(self, project: dict, job: dict, pr: dict) -> str:
        token = config.routine_token(project["id"])
        if token is None:
            return "no routine token to start the attack with"
        key = secrets.token_hex(8)
        with self.db.transaction(write=True) as conn:
            run_id = conn.execute(
                "INSERT INTO runs (job_id, kind, key, branch, pr, head_sha, started_at) VALUES (?, 'break', ?, ?, ?, ?, ?)",
                (job["id"], key, pr["head"]["ref"], pr["number"], pr["head"]["sha"], clock.now()),
            ).lastrowid
        try:
            url = self.routines.fire(project["routine_id"], token, break_text(job, project, pr, key))
        except StartRefused as exc:  # surely not running: the next tick tries again
            with self.db.transaction(write=True) as conn:
                conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            return f"could not start the attack: {exc}"
        except StartUnknown:
            pass  # wait for a verdict
        else:
            with self.db.transaction(write=True) as conn:
                conn.execute("UPDATE runs SET session_url = ? WHERE id = ?", (url, run_id))
        return "another session is trying to break it"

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
    """The oldest queued job that may start now."""
    if jobs.in_states(conn, project["id"], *jobs.ACTIVE):
        return None
    for job in jobs.in_states(conn, project["id"], "queued"):
        if all(jobs.get_job(conn, d)["state"] in ("staged", "released") for d in job["depends"]):
            return job
    return None


def _runs(conn: sqlite3.Connection, job: dict, kind: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM runs WHERE job_id = ? AND kind = ? ORDER BY id", (job["id"], kind)).fetchall()


def _timed_out(run: sqlite3.Row, hours: float) -> bool:
    started = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00"))
    return clock.utcnow() - started > timedelta(hours=hours)


def _release_body(staged: list[dict]) -> str:
    return "\n".join(["Jobs on staging, ready for you to release:", "", *(f"- Job {j['id']}: {j['title']}" for j in staged)])
