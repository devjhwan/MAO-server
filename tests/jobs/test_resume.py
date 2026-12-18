"""Recording that a session stopped by the usage limit was told to continue."""

import json

import pytest


def resume(client, job_id, **body):
    return client.post(f"/jobs/{job_id}/resumed", json=body or None)


@pytest.mark.parametrize("pr", [False, True])
def test_a_running_or_checking_job_is_resumed(client, add, engine, github, job, pr):
    job_id = add()
    engine.tick()
    if pr:
        github.open("claude/job-1-1")
        engine.tick()
    before = job(job_id)
    r = resume(client, job_id, reason="usage limit reset")
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["detail"]) == (before["state"], before["detail"])
    assert before["state"] == ("checking" if pr else "running")
    assert job(job_id)["events"][-1]["action"] == "resumed" and job(job_id)["events"][-1]["detail"] == "usage limit reset"
    assert resume(client, job_id).status_code == 200 and job(job_id)["events"][-1]["detail"] == ""


@pytest.mark.parametrize("state", ["queued", "failed", "cancelled", "staged", "released"])
def test_other_states_are_refused(client, add, job, state, app):
    job_id = add()
    with app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))
    events = job(job_id)["events"]
    r = resume(client, job_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "WRONG_STATE"
    assert job(job_id)["events"] == events


def test_unknown_job_and_bad_reason(client, add, engine):
    assert resume(client, 99).status_code == 404
    job_id = add()
    engine.tick()
    assert resume(client, job_id, reason="x" * 201).status_code == 400
    assert resume(client, job_id, other="x").status_code == 400


@pytest.mark.parametrize("scope, status", [("read", 403), ("write", 200), ("admin", 200)])
def test_needs_write_scope(client, add, engine, scope, status):
    job_id = add()
    engine.tick()
    token = client.post("/auth/tokens", json={"name": scope, "scope": scope}).json()["token"]
    r = client.post(f"/jobs/{job_id}/resumed", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == status


def test_record_resume_tool(client, add, engine, job):
    def tool(**arguments):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "record_resume", "arguments": arguments}})
        result = r.json()["result"]
        return result.get("isError", False), result["content"][0]["text"]

    job_id = add()
    assert tool(job_id=job_id) == (True, f"job {job_id} is queued: only a running or checking job is resumed")
    assert tool(job_id=99) == (True, "job 99 not found")
    engine.tick()
    error, text = tool(job_id=job_id, reason="usage limit")
    assert not error and json.loads(text)["state"] == "running"
    assert [(e["action"], e["detail"]) for e in job(job_id)["events"]][-1] == ("resumed", "usage limit")
