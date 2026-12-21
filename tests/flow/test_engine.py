"""A job's way from request to release."""

from datetime import datetime, timedelta, timezone

import pytest

from board.core import config
from board.flow.engine import new_branch
from board.flow.routines import StartRefused, StartUnknown


@pytest.fixture
def started(add, engine, job, github):
    """A running job: (id, opens its PR)."""
    job_id = add()
    engine.tick()

    def open_pr(**fields):
        return github.open(job(job_id)["runs"][-1]["branch"], **fields)
    return job_id, open_pr


def state(job, job_id):
    j = job(job_id)
    return j["state"], j["detail"]


def test_from_request_to_release(started, engine, job, github, routines):
    job_id, open_pr = started
    (routine, token, text), = routines.fired
    assert (routine, token) == ("trig_1", "routine-secret")
    assert "Please add it" in text and "it works" in text and "claude/job-1-1" in text
    assert job(job_id)["state"] == "running"
    assert job(job_id)["runs"][0]["session_url"] == "https://claude.ai/code/session"

    pr = open_pr()
    engine.tick()
    assert state(job, job_id) == ("checking", "test: pending")

    github.checks["sha1"] = "success"
    engine.tick()
    assert github.calls == [("merge", 1, "sha1")]
    done = job(job_id)
    assert done["state"] == "staged" and done["runs"][0]["summary"] == "It works."
    release = github.prs[done["release_pr"]]
    assert (release["head"]["ref"], release["base"]["ref"]) == ("staging", "main")
    assert "Add divide" in release["body"]

    engine.tick()
    assert github.calls == [("merge", pr["number"], "sha1")], "the server never merges to main"
    assert job(job_id)["state"] == "staged"

    release["merged_at"] = "now"
    engine.tick()
    assert job(job_id)["state"] == "released"
    assert [e["action"] for e in job(job_id)["events"]] == ["queued", "running", "checking", "staged", "released"]
    assert len(routines.fired) == 1


@pytest.mark.parametrize("fields, check", [({"draft": True}, "success"), ({}, "failure"), ({}, "pending")])
def test_not_merged_until_ready(started, engine, job, github, fields, check):
    job_id, open_pr = started
    open_pr(**fields)
    github.checks["sha1"] = check
    engine.tick()
    assert job(job_id)["state"] == "checking" and not github.calls


def test_every_required_check_must_pass(started, engine, job, github, client):
    job_id, open_pr = started
    client.patch("/projects/lab", json={"checks": ["test", "lint"]})
    open_pr()
    github.check = lambda repo, sha, name: {"test": "success", "lint": "failure"}[name]
    engine.tick()
    assert state(job, job_id) == ("checking", "lint: failure") and not github.calls


def test_changes_to_the_checks_wait_for_a_person(started, engine, job, github, clock):
    job_id, open_pr = started
    pr = open_pr()
    github.checks["sha1"] = "success"
    github.files[1] = ["calc.py", ".github/workflows/test.yml"]
    clock.advance(days=3)
    engine.tick()
    assert job(job_id)["state"] == "checking" and "needs a person" in job(job_id)["detail"] and not github.calls
    pr.update(merged_at="now", state="closed")
    engine.tick()
    assert job(job_id)["state"] == "staged"


@pytest.mark.parametrize("path", [".gitleaksignore", ".gitleaks.toml", ".claude/skills/x/SKILL.md"])
def test_changes_to_protected_paths_wait_for_a_person(started, engine, job, github, path):
    job_id, open_pr = started
    open_pr()
    github.checks["sha1"] = "success"
    github.files[1] = ["calc.py", path]
    engine.tick()
    assert state(job, job_id) == ("checking", f"needs a person to merge: changes {path}") and not github.calls


def test_files_only_named_like_protected_ones_merge(started, engine, job, github):
    job_id, open_pr = started
    open_pr()
    github.checks["sha1"] = "success"
    github.files[1] = ["docs/.gitleaksignore", ".gitleaks.toml.example", "github/ci.yml", "board/x.py", "claude.md", "claude/x.md"]
    engine.tick()
    assert job(job_id)["state"] == "staged"


def test_refused_merge_is_tried_again(started, engine, job, github):
    job_id, open_pr = started
    open_pr()
    github.checks["sha1"] = "success"
    github.refuse_merge = True
    engine.tick()
    assert state(job, job_id) == ("checking", "GitHub refused the merge (409)")
    github.refuse_merge = False
    engine.tick()
    assert job(job_id)["state"] == "staged"


def test_stuck_session_reports_why(started, engine, job):
    job_id, open_pr = started
    pr = open_pr(title="[stuck] no database", body="There is no database.", draft=True)
    engine.tick()
    assert state(job, job_id) == ("failed", "stuck: There is no database.") and pr["state"] == "closed"


def test_closed_pr_fails_the_job_and_retry_uses_a_new_branch(started, engine, job, client, routines):
    job_id, open_pr = started
    open_pr(state="closed")
    engine.tick()
    assert job(job_id)["state"] == "failed"
    assert client.post(f"/jobs/{job_id}/retry").json()["state"] == "queued"
    engine.tick()
    engine.tick()
    assert job(job_id)["state"] == "running", "the old PR must not count"
    assert [r["branch"] for r in job(job_id)["runs"]] == ["claude/job-1-1", "claude/job-1-2"]
    assert len(routines.fired) == 2


@pytest.mark.parametrize("with_pr, detail", [(False, "no pull request in time"),
                                               (True, "not ready in time: the pull request is a draft")])
def test_timeout(add, engine, job, github, clock, with_pr, detail):
    job_id = add()
    engine.tick()
    if with_pr:
        pr = github.open("claude/job-1-1", draft=True)
        github.committed[pr["head"]["sha"]] = clock.now.isoformat()
    clock.advance(hours=5)
    engine.tick()
    assert job(job_id)["state"] in ("running", "checking")
    clock.advance(hours=1, seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", detail)


def test_a_job_timeout_counts_from_the_latest_run(add, engine, job, github, clock, monkeypatch):
    monkeypatch.setattr(config, "QA_TIMEOUT_HOURS", 24)
    job_id = add(light=False)
    engine.tick()
    clock.advance(hours=5)
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()  # starts the QA session
    clock.advance(hours=6)
    engine.tick()
    assert state(job, job_id) == ("checking", "a QA session is checking it")
    clock.advance(seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", "not ready in time: a QA session is checking it")


@pytest.mark.parametrize("with_pr, detail", [(False, "no pull request in time"),
                                               (True, "not ready in time: the pull request is a draft")])
def test_a_resume_resets_the_job_timeout(add, engine, job, github, clock, client, with_pr, detail):
    job_id = add()
    engine.tick()
    if with_pr:
        github.open("claude/job-1-1", draft=True)
    clock.advance(hours=5)
    assert client.post(f"/jobs/{job_id}/resumed").status_code == 200
    clock.advance(hours=6)
    engine.tick()
    assert job(job_id)["state"] in ("running", "checking")
    clock.advance(seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", detail)


def test_a_new_head_commit_resets_the_job_timeout(add, engine, job, github, clock):
    job_id = add()
    engine.tick()
    pr = github.open("claude/job-1-1", draft=True)
    clock.advance(hours=5)
    github.committed[pr["head"]["sha"]] = clock.now.isoformat().replace("+00:00", "Z")
    clock.advance(hours=6)
    engine.tick()
    assert state(job, job_id) == ("checking", "the pull request is a draft")
    clock.advance(seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", "not ready in time: the pull request is a draft")


def test_one_job_at_a_time_and_the_next_starts_after_staging(started, add, engine, job, github, routines):
    first, open_pr = started
    second = add("Second")
    engine.tick()
    assert job(second)["state"] == "queued" and len(routines.fired) == 1
    open_pr()
    github.checks["sha1"] = "success"
    engine.tick()
    assert (job(first)["state"], job(second)["state"]) == ("staged", "running")


def test_dependency_must_reach_staging(started, add, engine, job, client):
    first, _ = started
    dependent, other = add("Dependent", depends=[first]), add("Other")
    client.post(f"/jobs/{first}/cancel")
    engine.tick()
    assert (job(dependent)["state"], job(other)["state"]) == ("queued", "running")


def test_cancelled_work_is_never_merged(started, engine, job, github, client):
    job_id, open_pr = started
    open_pr()
    github.checks["sha1"] = "success"
    client.post(f"/jobs/{job_id}/cancel")
    engine.tick()
    assert job(job_id)["state"] == "cancelled" and not github.calls


def test_cancelled_while_github_was_asked(started, engine, job, github, client):
    job_id, open_pr = started
    open_pr()

    def check(repo, sha, name):
        client.post(f"/jobs/{job_id}/cancel")
        return "success"
    github.check = check
    engine.tick()
    assert job(job_id)["state"] == "cancelled" and not github.calls


def test_refused_start_fails_the_job(add, engine, job, routines):
    routines.error = StartRefused("bad token")
    job_id = add()
    engine.tick()
    assert state(job, job_id) == ("failed", "bad token")


def types(job, job_id):
    return [e["action"] for e in job(job_id)["events"]]


@pytest.fixture
def refused(add, engine, routines, clock):
    """A job whose start was refused for a passing reason: its id."""
    routines.error = StartRefused("routine API answered 429: busy", retry=True)
    job_id = add()
    engine.tick()
    return job_id


def test_a_passing_refusal_is_tried_again_every_10_minutes(refused, engine, job, routines, clock):
    j = job(refused)
    assert (j["state"], j["detail"], j["runs"]) == ("queued", "routine API answered 429: busy", [])
    assert (j["start_refused_at"], j["start_retry_at"]) == ("2026-01-01T00:00:00Z", "2026-01-01T00:10:00Z")
    clock.advance(minutes=9, seconds=59)
    engine.tick()
    assert len(routines.fired) == 1
    clock.advance(seconds=1)
    routines.error = StartRefused("could not reach the routine API: down", retry=True)
    engine.tick()
    j = job(refused)
    assert len(routines.fired) == 2 and (j["state"], j["detail"]) == ("queued", "could not reach the routine API: down")
    assert (j["start_refused_at"], j["start_retry_at"]) == ("2026-01-01T00:00:00Z", "2026-01-01T00:20:00Z")
    clock.advance(minutes=10)
    routines.error = None
    engine.tick()
    j = job(refused)
    assert j["state"] == "running" and len(routines.fired) == 3 and len(j["runs"]) == 1
    assert j["runs"][0]["session_url"] == "https://claude.ai/code/session"
    assert (j["start_refused_at"], j["start_retry_at"]) == (None, None)
    assert types(job, refused) == ["queued", "start_retried", "start_retried", "running"]
    assert [e["detail"] for e in j["events"] if e["action"] == "start_retried"] == [
        "routine API answered 429: busy", "could not reach the routine API: down"]


def test_retry_after_is_waited_for(add, engine, job, routines, clock):
    routines.error = StartRefused("routine API answered 429: busy", retry=True,
                                  retry_at=clock.now + timedelta(minutes=25))
    job_id = add()
    engine.tick()
    assert job(job_id)["start_retry_at"] == "2026-01-01T00:25:00Z"
    clock.advance(minutes=24)
    engine.tick()
    assert len(routines.fired) == 1
    clock.advance(minutes=1)
    routines.error = None
    engine.tick()
    assert job(job_id)["state"] == "running" and len(routines.fired) == 2


def test_a_job_not_started_6_hours_after_the_first_refusal_fails(refused, engine, job, routines, clock):
    for _ in range(36):
        clock.advance(minutes=10)
        engine.tick()
    assert job(refused)["state"] == "queued" and len(routines.fired) == 37  # the last one at 6 hours exactly
    clock.advance(seconds=1)
    engine.tick()
    assert state(job, refused) == ("failed", "routine API answered 429: busy")
    assert len(routines.fired) == 37 and types(job, refused)[-1] == "failed"


def test_a_job_waiting_past_6_hours_fails_without_being_tried(add, engine, job, routines, clock):
    routines.error = StartRefused("routine API answered 429: busy", retry=True, retry_at=clock.now + timedelta(hours=8))
    job_id = add()
    engine.tick()
    clock.advance(hours=6, seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", "routine API answered 429: busy") and len(routines.fired) == 1


def test_a_retry_after_past_any_date_waits_until_the_limit(add, engine, job, routines, clock):
    routines.error = StartRefused("routine API answered 429: busy", retry=True,
                                  retry_at=datetime.max.replace(tzinfo=timezone.utc))
    job_id = add()
    engine.tick()
    assert job(job_id)["state"] == "queued" and job(job_id)["runs"] == []
    clock.advance(hours=6, seconds=1)
    engine.tick()
    assert state(job, job_id) == ("failed", "routine API answered 429: busy") and len(routines.fired) == 1


def test_the_limit_follows_the_job_timeout(refused, engine, job, monkeypatch, clock):
    monkeypatch.setattr(config, "JOB_TIMEOUT_HOURS", 0.5)
    clock.advance(minutes=31)
    engine.tick()
    assert job(refused)["state"] == "failed"


def test_another_refusal_while_waiting_fails_at_once(refused, engine, job, routines, clock):
    clock.advance(minutes=10)
    routines.error = StartRefused("routine API answered 401: bad token")
    engine.tick()
    assert state(job, refused) == ("failed", "routine API answered 401: bad token")


def test_a_job_cancelled_while_waiting_is_not_started(refused, engine, job, routines, client, clock):
    client.post(f"/jobs/{refused}/cancel")
    routines.error = None
    clock.advance(hours=1)
    engine.tick()
    assert job(refused)["state"] == "cancelled" and len(routines.fired) == 1
    assert client.post(f"/jobs/{refused}/retry").json()["start_refused_at"] is None
    engine.tick()
    assert job(refused)["state"] == "running" and types(job, refused).count("start_retried") == 0


def test_a_job_cancelled_while_its_start_is_refused_stays_cancelled(add, engine, job, routines, client):
    job_id = add()

    def fire(*args):
        client.post(f"/jobs/{job_id}/cancel")
        raise StartRefused("routine API answered 429: busy", retry=True)
    routines.fire = fire
    engine.tick()
    j = job(job_id)
    assert j["state"] == "cancelled" and j["runs"] == [] and types(job, job_id) == ["queued", "cancelled"]


def test_while_waiting_no_other_job_starts_and_none_twice(refused, add, engine, job, routines, clock):
    second = add("Second")
    engine.tick()
    assert job(second)["state"] == "queued" and len(routines.fired) == 1
    clock.advance(minutes=10)
    routines.error = None
    for _ in range(3):
        engine.tick()
    assert (job(refused)["state"], job(second)["state"]) == ("running", "queued") and len(routines.fired) == 2


@pytest.mark.parametrize("error", [StartUnknown("lost"), RuntimeError("crash")])
def test_a_job_is_never_started_twice(add, engine, job, routines, error):
    routines.error = error
    job_id = add()
    for _ in range(3):
        engine.tick()
    assert job(job_id)["state"] == "running" and len(routines.fired) == 1


def test_without_a_routine_token_nothing_starts(add, engine, job, routines, monkeypatch):
    monkeypatch.delenv("MAO_ROUTINE_TOKEN")
    job_id = add()
    engine.tick()
    assert job(job_id)["state"] == "queued" and not routines.fired


def test_a_project_may_have_its_own_routine_token(add, engine, routines, monkeypatch):
    monkeypatch.setenv("MAO_ROUTINE_TOKEN_LAB", "its own")
    add()
    engine.tick()
    assert routines.fired[0][1] == "its own"


def test_github_outage_changes_nothing(started, engine, job, github):
    job_id, _ = started
    github.down = True
    engine.tick()
    assert job(job_id)["state"] == "running"


def _stage(engine, github, job, job_id):
    pr = github.open(job(job_id)["runs"][-1]["branch"])
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()


def test_second_job_joins_the_open_release(started, add, engine, job, github):
    first, _ = started
    second = add("Second")
    _stage(engine, github, job, first)
    _stage(engine, github, job, second)
    assert job(first)["release_pr"] == job(second)["release_pr"]
    body = github.prs[job(first)["release_pr"]]["body"]
    assert "Add divide" in body and "Second" in body


def test_closed_release_is_not_reopened(started, engine, job, github):
    job_id, _ = started
    _stage(engine, github, job, job_id)
    github.prs[job(job_id)["release_pr"]]["state"] = "closed"
    count = len(github.prs)
    engine.tick()
    assert len(github.prs) == count and job(job_id)["state"] == "staged"


def test_staged_work_already_on_main_is_released(started, engine, job, github):
    job_id, _ = started
    github.ahead = 0
    _stage(engine, github, job, job_id)
    assert job(job_id)["state"] == "released"


def test_branches_never_repeat():
    """Job 1 of a new DB must not be taken for job 1 of an old one, whose PR is merged."""
    assert new_branch({"id": 1}) != new_branch({"id": 1})
