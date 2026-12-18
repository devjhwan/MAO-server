"""Amending: correcting the request and criteria of a job before it reaches staging."""

import json

import pytest

NEW = {"request": "Please add divide, rounded to two places", "criteria": ["divide(1, 3) == 0.33"]}


def set_state(client, job_id, state):
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))


@pytest.mark.parametrize("state", ["queued", "running", "checking", "failed"])
def test_a_job_not_on_staging_is_amended(client, add, job, state):
    job_id = add()
    set_state(client, job_id, state)
    r = client.patch(f"/jobs/{job_id}", json=NEW)
    assert r.status_code == 200, r.text
    assert (r.json()["request"], r.json()["criteria"], r.json()["state"]) == (NEW["request"], NEW["criteria"], state)
    event = job(job_id)["events"][-1]
    assert event["action"] == "amended"
    assert json.loads(event["detail"]) == {"request": "Please add it", "criteria": ["it works"]}


@pytest.mark.parametrize("key", ["request", "criteria"])
def test_only_the_keys_sent_change(client, add, job, key):
    job_id = add()
    before = job(job_id)
    amended = client.patch(f"/jobs/{job_id}", json={key: NEW[key]}).json()
    assert amended == {**{k: before[k] for k in amended}, key: NEW[key], "updated_at": amended["updated_at"]}
    assert json.loads(job(job_id)["events"][-1]["detail"]) == {key: before[key]}


def test_previous_values_are_kept_in_full(client, add, job):
    job_id = add(request="x" * 8000)
    client.patch(f"/jobs/{job_id}", json={"request": "short"})
    client.patch(f"/jobs/{job_id}", json={"request": "shorter"})
    details = [json.loads(e["detail"]) for e in job(job_id)["events"] if e["action"] == "amended"]
    assert details == [{"request": "x" * 8000}, {"request": "short"}]


@pytest.mark.parametrize("state", ["staged", "released", "cancelled"])
def test_other_states_are_refused(client, add, job, state):
    job_id = add()
    set_state(client, job_id, state)
    r = client.patch(f"/jobs/{job_id}", json=NEW)
    assert r.status_code == 409 and state in r.text
    assert job(job_id)["request"] == "Please add it" and job(job_id)["events"][-1]["action"] != "amended"


@pytest.mark.parametrize("body", [{}, {"request": " "}, {"request": None}, {"criteria": []}, {"criteria": ["a\nb"]},
                                  {"criteria": ["c"] * 21}, {"request": "x" * 8001}, {"title": "t"}])
def test_bad_amendments_are_refused(client, add, job, body):
    job_id = add()
    assert client.patch(f"/jobs/{job_id}", json=body).status_code == 400
    assert job(job_id)["request"] == "Please add it"


def test_an_unknown_job_is_not_found(client, lab):
    assert client.patch("/jobs/99", json=NEW).status_code == 404


def test_sessions_started_afterwards_get_the_new_text(client, add, engine, github, routines):
    job_id = add(light=False)
    engine.tick()
    assert "Please add it" in routines.fired[-1][2]
    client.patch(f"/jobs/{job_id}", json=NEW)
    github.open("claude/job-1-1", sha="a" * 40)
    github.checks["a" * 40] = "success"
    engine.tick()
    text = routines.fired[-1][2]
    assert text.startswith("QA of job") and NEW["request"] in text and "1. divide(1, 3) == 0.33" in text
    assert "Please add it" not in text and "it works" not in text
