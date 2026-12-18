"""The stage of a job: the step it is at, or where it stopped."""

import pytest

A, B = "a" * 40, "b" * 40


def stage(job, job_id):
    j = job(job_id)
    return j["state"], j["stage"]


@pytest.fixture
def checking(add, engine, github, job, clock):
    """checking(light, check): a job whose PR is open, its checks as `check`; returns its id."""
    def run(light=False, check="pending"):
        job_id = add(light=light)
        assert stage(job, job_id) == ("queued", "implement")
        engine.tick()
        assert stage(job, job_id) == ("running", "implement")
        github.open(f"claude/job-{job_id}-1", sha=A)
        github.checks[A] = check
        engine.tick()
        return job_id
    return run


def _qa_done(engine, github, routines):
    key = routines.fired[-1][2].split("MAO-QA ")[1].split(" ")[0]
    github.said.append(f"MAO-QA {key} DONE {A}")
    engine.tick()


def test_through_every_stage_to_done(checking, engine, github, job, routines):
    job_id = checking()
    assert stage(job, job_id) == ("checking", "ci")
    github.checks[A] = "success"
    engine.tick()
    assert stage(job, job_id) == ("checking", "qa")
    _qa_done(engine, github, routines)
    assert job(job_id)["detail"] == "the QA tests are running" and stage(job, job_id) == ("checking", "qa")
    github.refuse_merge = True
    github.finish(A)
    engine.tick()
    assert stage(job, job_id) == ("checking", "merge") and "refused the merge" in job(job_id)["detail"]
    github.refuse_merge = False
    engine.tick()
    assert stage(job, job_id) == ("staged", "release")
    github.prs[job(job_id)["release_pr"]]["merged_at"] = "now"
    engine.tick()
    assert stage(job, job_id) == ("released", "done")


def test_a_draft_waits_in_ci(add, engine, github, job):
    job_id = add()
    engine.tick()
    github.open("claude/job-1-1", draft=True)
    engine.tick()
    assert job(job_id)["detail"] == "the pull request is a draft" and stage(job, job_id) == ("checking", "ci")


def test_failed_qa_stays_in_qa_and_a_fix_goes_back_to_ci(checking, engine, github, job, routines):
    job_id = checking(check="success")
    _qa_done(engine, github, routines)
    github.finish(A, passed=False)
    engine.tick()
    assert job(job_id)["detail"].startswith("the QA tests failed") and stage(job, job_id) == ("checking", "qa")
    github.prs[1]["head"]["sha"] = B
    engine.tick()
    assert stage(job, job_id) == ("checking", "ci")


@pytest.mark.parametrize("project_qa, light", [(False, False), (True, True)])
def test_without_qa_never_qa(client, checking, engine, github, job, project_qa, light):
    client.patch("/projects/lab", json={"qa": project_qa})
    job_id = checking(light=light, check="success")
    assert stage(job, job_id) == ("staged", "release")
    assert [e["action"] for e in job(job_id)["events"]] == ["queued", "running", "staged"]


def test_qa_false_stops_in_ci_or_merge(client, checking, engine, github, job, clock):
    client.patch("/projects/lab", json={"qa": False})
    job_id = checking(check="failure")
    assert stage(job, job_id) == ("checking", "ci")
    github.checks[A] = "success"
    github.refuse_merge = True
    engine.tick()
    assert stage(job, job_id) == ("checking", "merge")
    clock.advance(hours=7)
    engine.tick()
    assert stage(job, job_id) == ("failed", "merge")


def test_needs_a_person_is_merge(checking, engine, github, job):
    github.files[1] = [".github/workflows/test.yml"]
    job_id = checking(check="success")
    assert job(job_id)["detail"].startswith("needs a person to merge") and stage(job, job_id) == ("checking", "merge")
    github.prs[1].update(merged_at="now", state="closed")
    engine.tick()
    assert stage(job, job_id) == ("staged", "release")


def test_a_silent_qa_session_needs_a_person(checking, engine, job, clock):
    job_id = checking(check="success")
    clock.advance(hours=10)
    engine.tick()
    assert job(job_id)["detail"].startswith("needs a person to merge") and stage(job, job_id) == ("checking", "merge")


@pytest.mark.parametrize("where, check, qa_passed", [("ci", "failure", None), ("qa", "success", False),
                                                    ("merge", "success", True)])
def test_failed_where_it_stopped(checking, engine, github, job, routines, clock, where, check, qa_passed):
    job_id = checking(check=check)
    if qa_passed is not None:
        github.refuse_merge = True
        _qa_done(engine, github, routines)
        github.finish(A, passed=qa_passed)
        engine.tick()
    clock.advance(hours=7)
    engine.tick()
    assert job(job_id)["detail"].startswith("not ready in time") and stage(job, job_id) == ("failed", where)


def test_failed_without_a_pull_request_is_implement(add, engine, job, clock):
    job_id = add()
    engine.tick()
    clock.advance(hours=7)
    engine.tick()
    assert job(job_id)["detail"] == "no pull request in time" and stage(job, job_id) == ("failed", "implement")


def test_a_closed_pull_request_fails_where_it_was(checking, engine, github, job):
    job_id = checking()
    github.prs[1]["state"] = "closed"
    engine.tick()
    assert stage(job, job_id) == ("failed", "ci")


@pytest.mark.parametrize("where, check", [("implement", None), ("ci", "pending"), ("qa", "success")])
def test_cancelled_where_it_stopped_and_retried_from_implement(client, add, checking, engine, job, where, check):
    job_id = add() if check is None else checking(check=check)
    r = client.post(f"/jobs/{job_id}/cancel", json={})
    assert r.json()["stage"] == where and stage(job, job_id) == ("cancelled", where)
    r = client.post(f"/jobs/{job_id}/retry", json={})
    assert (r.json()["state"], r.json()["stage"]) == ("queued", "implement")


def test_cancelled_when_a_person_must_merge(client, checking, github, job):
    github.files[1] = [".gitleaks.toml"]
    job_id = checking(check="success")
    assert client.post(f"/jobs/{job_id}/cancel", json={}).json()["stage"] == "merge"


def test_a_revision_starts_at_implement(client, checking, github, job):
    client.patch("/projects/lab", json={"qa": False})
    job_id = checking(check="success")
    r = client.post(f"/jobs/{job_id}/revise", json={"change": "Rename it", "criteria": ["renamed"]})
    assert r.status_code == 201, r.text
    assert (r.json()["state"], r.json()["stage"]) == ("queued", "implement")
    assert [j["stage"] for j in client.get("/jobs").json()["contents"]] == ["implement", "release"]
