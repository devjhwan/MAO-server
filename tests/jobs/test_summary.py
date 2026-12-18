"""The summary of a job: plain text for people, never sent to sessions."""

import json

import pytest

from test_amend import set_state

TEXT = "나누기를 추가합니다.\n\n  계산기에 없어서요.  \n"


def test_registered_without_a_summary_it_is_empty(client, add, job):
    job_id = add()
    assert job(job_id)["summary"] == ""


def test_the_summary_is_kept_as_given_in_every_response(client, add, job):
    job_id = add(summary=TEXT)
    assert job(job_id)["summary"] == TEXT
    assert [j["summary"] for j in client.get("/jobs").json()["contents"]] == [TEXT]
    assert client.post(f"/jobs/{job_id}/cancel").json()["summary"] == TEXT
    assert client.post(f"/jobs/{job_id}/retry").json()["summary"] == TEXT


@pytest.mark.parametrize("value", [None, 1, ["a"], "x" * 1001])
def test_a_bad_summary_is_refused(client, lab, value):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"], "summary": value}
    r = client.post("/jobs", json=body)
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_REQUEST"
    assert client.get("/jobs").json()["contents"] == []


@pytest.mark.parametrize("value", [None, 1, "x" * 1001])
def test_a_bad_summary_amendment_is_refused(client, add, job, value):
    job_id = add(summary="s")
    r = client.patch(f"/jobs/{job_id}", json={"summary": value})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_REQUEST"
    assert job(job_id)["summary"] == "s"


def test_the_longest_summary_is_accepted(client, add, job):
    assert job(add(summary="x" * 1000))["summary"] == "x" * 1000


@pytest.mark.parametrize("state", ["queued", "running", "checking", "failed", "staged", "released"])
def test_the_summary_alone_is_amended(client, add, job, state):
    job_id = add(summary="old")
    set_state(client, job_id, state)
    r = client.patch(f"/jobs/{job_id}", json={"summary": TEXT})
    assert r.status_code == 200, r.text
    assert (r.json()["summary"], r.json()["request"], r.json()["state"]) == (TEXT, "Please add it", state)
    assert json.loads(job(job_id)["events"][-1]["detail"]) == {"summary": "old"}
    assert client.patch(f"/jobs/{job_id}", json={"summary": ""}).json()["summary"] == ""


def test_a_cancelled_job_keeps_its_summary(client, add, job):
    job_id = add(summary="old")
    set_state(client, job_id, "cancelled")
    assert client.patch(f"/jobs/{job_id}", json={"summary": "new"}).status_code == 409
    assert job(job_id)["summary"] == "old"


@pytest.mark.parametrize("state", ["staged", "released"])
def test_with_the_request_a_job_on_staging_is_still_refused(client, add, job, state):
    job_id = add(summary="old")
    set_state(client, job_id, state)
    assert client.patch(f"/jobs/{job_id}", json={"summary": "new", "request": "other"}).status_code == 409
    assert (job(job_id)["summary"], job(job_id)["request"]) == ("old", "Please add it")


def test_amended_together_with_the_request(client, add, job):
    job_id = add(summary="old")
    amended = client.patch(f"/jobs/{job_id}", json={"summary": "new", "request": "other"}).json()
    assert (amended["summary"], amended["request"], amended["criteria"]) == ("new", "other", ["it works"])
    assert json.loads(job(job_id)["events"][-1]["detail"]) == {"request": "Please add it", "summary": "old"}


def test_sessions_never_get_the_summary(client, add, engine, github, routines):
    add(light=False, summary="SUMMARY-FOR-PEOPLE")
    engine.tick()
    github.open("claude/job-1-1", sha="a" * 40)
    github.checks["a" * 40] = "success"
    engine.tick()
    texts = [fired[2] for fired in routines.fired]
    assert texts[0].startswith("Job 1") and texts[1].startswith("QA of job 1")
    assert not any("SUMMARY-FOR-PEOPLE" in text for text in texts)
