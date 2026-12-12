"""A job's way from request to release."""

import pytest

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
    assert [e["type"] for e in job(job_id)["events"]] == ["queued", "running", "checking", "staged", "released"]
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


@pytest.mark.parametrize("path", [".gitleaksignore", ".gitleaks.toml"])
def test_changes_to_the_secret_scan_config_wait_for_a_person(started, engine, job, github, path):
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
    github.files[1] = ["docs/.gitleaksignore", ".gitleaks.toml.example", "github/ci.yml"]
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


@pytest.mark.parametrize("with_pr", [False, True])
def test_timeout(add, engine, job, github, clock, with_pr):
    job_id = add()
    engine.tick()
    if with_pr:
        github.open("claude/job-1-1")
    clock.advance(hours=5)
    engine.tick()
    assert job(job_id)["state"] in ("running", "checking")
    clock.advance(hours=2)
    engine.tick()
    assert job(job_id)["state"] == "failed"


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
