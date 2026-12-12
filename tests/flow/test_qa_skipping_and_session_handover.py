"""Who skips QA without the QA repository, and how a new QA session takes over from an earlier one."""

import re

from board.core import config

A, B = "a" * 40, "b" * 40


def _green_pr(engine, github, sha=A):
    engine.tick()
    pr = github.open("claude/job-1-1", sha=sha)
    github.checks[sha] = "success"
    engine.tick()
    return pr


def _key(routines):
    return re.findall(r"MAO-QA (\w+) DONE", routines.fired[-1][2])[0]


def test_light_jobs_merge_without_a_qa_repository(add, engine, github, job, routines, monkeypatch):
    monkeypatch.setattr(config, "QA_REPO", None)
    job_id = add(light=True)
    _green_pr(engine, github)
    assert job(job_id)["state"] == "staged" and len(routines.fired) == 1 and not github.dispatched


def test_projects_without_qa_merge_without_a_qa_repository(client, add, engine, github, job, routines, monkeypatch):
    monkeypatch.setattr(config, "QA_REPO", None)
    client.patch("/projects/lab", json={"qa": False})
    job_id = add(light=False)
    _green_pr(engine, github)
    assert job(job_id)["state"] == "staged" and len(routines.fired) == 1
    assert "None" not in routines.fired[0][2]


def test_turning_qa_off_lets_a_waiting_job_merge(client, add, engine, github, job, routines):
    job_id = add(light=False)
    _green_pr(engine, github)
    assert job(job_id)["detail"] == "a QA session is checking it"
    assert client.patch("/projects/lab", json={"qa": False}).json()["qa"] is False
    engine.tick()
    assert job(job_id)["state"] == "staged" and github.calls == [("merge", 1, A)] and not github.dispatched


def test_a_new_session_gets_its_own_qa_run(add, engine, github, job, routines):
    """The head moved while qa.yml ran for the first session: the old run's failure is not the new session's."""
    github.branches.add(("me/qa", "qa/job-1"))
    job_id = add(light=False)
    pr = _green_pr(engine, github)
    first = _key(routines)
    github.said.append(f"MAO-QA {first} DONE {A}")
    engine.tick()
    pr["head"]["sha"] = B
    github.checks[B] = "success"
    engine.tick()
    assert len(routines.fired) == 3
    github.finish(A, passed=False)
    engine.tick()
    assert job(job_id)["detail"] == "a QA session is checking it" and not github.commented

    github.said.append(f"MAO-QA {first} DONE {B}")  # the old key proves nothing now
    engine.tick()
    assert len(github.dispatched) == 1

    github.said.append(f"MAO-QA {_key(routines)} DONE {B}")
    engine.tick()
    assert github.dispatched[-1] == ("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": B})
    github.finish(B)
    engine.tick()
    assert job(job_id)["state"] == "staged" and github.calls == [("merge", 1, B)]
    assert len(github.commented) == 1 and "QA passed on " + B in github.commented[0][2]
