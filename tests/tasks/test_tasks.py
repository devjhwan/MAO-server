"""Tasks: the lead's sequential checklist (docs/design/workflow-model.md 7)."""

import pytest

from helpers import ask, error, get, get_wf, history, make_task, make_wf, running_wf, tstate, CRITERIA


def titles(client, wf_id):
    return [t["title"] for t in get_wf(client, wf_id)["tasks"]]


def test_create_task_in_plan(client):
    wf = running_wf(client)
    t = make_task(client, wf["id"], title="loop skeleton", constraints=["no new deps"],
                  inputs=["docs/design/sim.md", "INBOX-1 result"], criteria=[1])
    assert t["id"] == "INBOX-1" and t["workflow_id"] == wf["id"] and t["state"] == "waiting"
    assert (t["planned"], t["edited"], t["change_reason"]) == (True, False, None)
    assert (t["constraints"], t["inputs"], t["criteria"]) == (["no new deps"], ["docs/design/sim.md", "INBOX-1 result"], [1])
    assert get_wf(client, wf["id"])["task_counts"] == {"waiting": 1}


def test_tasks_in_draft_are_planned(client):
    wf = make_wf(client, criteria=CRITERIA)
    assert make_task(client, wf["id"])["planned"] is True


@pytest.mark.parametrize("body, code", [
    ({"criteria": [9]}, (422, "UNKNOWN_CRITERION")),
    ({"after": "INBOX-99"}, (422, "UNKNOWN_TASK")),
    ({"title": "two\nlines"}, (422, "VALIDATION_ERROR")),
    ({"title": "x", "assignee": "coder"}, (422, "VALIDATION_ERROR")),
])
def test_create_validation(client, body, code):
    wf = running_wf(client)
    assert error(client.post(f"/workflows/{wf['id']}/tasks", json={"title": "t", **body})) == code


def test_order_and_insertion(client):
    wf = running_wf(client)["id"]
    a = make_task(client, wf, title="a")
    make_task(client, wf, title="c")
    make_task(client, wf, title="b", after=a["id"])
    make_task(client, wf, title="zero", after="first")
    assert titles(client, wf) == ["zero", "a", "b", "c"]


def test_added_after_plan_started_needs_reason(client):
    wf = running_wf(client)["id"]
    a = make_task(client, wf, title="a")
    tstate(client, a["id"], "in_progress")
    r = client.post(f"/workflows/{wf}/tasks", json={"title": "late"})
    assert error(r) == (422, "REASON_REQUIRED")
    t = make_task(client, wf, title="migrate format", reason="state format changed", after=a["id"])
    assert (t["planned"], t["change_reason"]) == (False, "state format changed")
    assert {"code": "tasks_added", "count": 1, "message": "1 task(s) added after the plan started"} in get_wf(client, wf)["risks"]


def test_edit_before_and_after_plan(client):
    wf = running_wf(client)["id"]
    a = make_task(client, wf, title="a")
    b = make_task(client, wf, title="b")
    r = client.patch(f"/tasks/{b['id']}", json={"title": "b2"}).json()
    assert (r["title"], r["edited"]) == ("b2", False)
    tstate(client, a["id"], "in_progress")
    assert error(client.patch(f"/tasks/{b['id']}", json={"constraints": ["keep format"]})) == (422, "REASON_REQUIRED")
    r = client.patch(f"/tasks/{b['id']}", json={"constraints": ["keep format"], "reason": "old saves exist"}).json()
    assert (r["edited"], r["change_reason"], r["constraints"]) == (True, "old saves exist", ["keep format"])
    hist = history(client, b["id"])
    assert hist[-1]["changes"] == {"constraints": [[], ["keep format"]]} and hist[-1]["meta"] == {"reason": "old saves exist"}
    # artifacts are not an edit
    r = client.patch(f"/tasks/{b['id']}", json={"artifacts": ["abc1234"]}).json()
    assert r["artifacts"] == ["abc1234"]


def test_move_after_plan_is_an_edit(client):
    wf = running_wf(client)["id"]
    a = make_task(client, wf, title="a")
    b = make_task(client, wf, title="b")
    c = make_task(client, wf, title="c")
    tstate(client, a["id"], "in_progress")
    r = client.patch(f"/tasks/{c['id']}", json={"after": a["id"], "reason": "c must come first"}).json()
    assert r["edited"] is True
    assert titles(client, wf) == ["a", "c", "b"]
    assert b["id"]


def test_one_task_at_a_time(client):
    wf = running_wf(client)["id"]
    a = make_task(client, wf)
    b = make_task(client, wf)
    assert tstate(client, a["id"], "in_progress").json()["started_at"] is not None
    r = tstate(client, b["id"], "in_progress")
    assert error(r) == (409, "TASK_IN_PROGRESS") and r.json()["error"]["task"] == a["id"]


def test_tasks_start_only_while_workflow_runs(client):
    wf = make_wf(client, criteria=CRITERIA)
    t = make_task(client, wf["id"])
    assert error(tstate(client, t["id"], "in_progress")) == (409, "WORKFLOW_NOT_RUNNING")


def test_done_needs_note_and_is_final(client):
    wf = running_wf(client)["id"]
    t = make_task(client, wf)
    tstate(client, t["id"], "in_progress")
    assert error(tstate(client, t["id"], "done")) == (422, "NOTE_REQUIRED")
    r = tstate(client, t["id"], "done", note="loop runs; interface is step(state)", concern=False, artifacts=["abc1234"]).json()
    assert (r["state"], r["note"], r["artifacts"], r["concern"]) == ("done", "loop runs; interface is step(state)", ["abc1234"], False)
    assert r["done_at"] is not None
    assert error(tstate(client, t["id"], "in_progress")) == (409, "INVALID_TRANSITION")
    assert error(client.patch(f"/tasks/{t['id']}", json={"title": "x", "reason": "y"})) == (409, "TASK_CLOSED")


def test_cancel_needs_reason_and_no_delete(client):
    wf = running_wf(client)["id"]
    t = make_task(client, wf)
    assert error(tstate(client, t["id"], "cancelled")) == (422, "REASON_REQUIRED")
    r = tstate(client, t["id"], "cancelled", reason="not needed after all").json()
    assert (r["state"], r["change_reason"]) == ("cancelled", "not needed after all")
    assert client.delete(f"/tasks/{t['id']}").status_code == 405


def test_block_with_non_blocking_request_escalates(client):
    wf = running_wf(client)["id"]
    t = make_task(client, wf)
    q = ask(client, wf, kind="question", question="which format?").json()
    assert q["blocking"] is False and get_wf(client, wf)["state"] == "in_progress"
    assert error(tstate(client, t["id"], "blocked")) == (422, "REASON_REQUIRED")
    r = tstate(client, t["id"], "blocked", reason="needs the format", request_id=q["id"]).json()
    assert (r["state"], r["blocked_reason"], r["request_id"]) == ("blocked", "needs the format", q["id"])
    assert client.get(f"/requests/{q['id']}").json()["blocking"] is True
    assert get_wf(client, wf)["state"] == "awaiting_human"
    r = tstate(client, t["id"], "waiting").json()
    assert (r["blocked_reason"], r["request_id"]) == (None, None)


def test_block_with_unknown_request(client):
    wf = running_wf(client)["id"]
    t = make_task(client, wf)
    assert error(tstate(client, t["id"], "blocked", reason="x", request_id=99)) == (404, "REQUEST_NOT_FOUND")


def test_list_and_get(client):
    wf = running_wf(client)["id"]
    t = make_task(client, wf)
    assert get(client, t["id"].lower())["id"] == t["id"]
    assert [x["id"] for x in client.get("/tasks", params={"workflow_id": wf.lower()}).json()] == [t["id"]]
    assert client.get("/tasks", params={"state": "done"}).json() == []
    assert error(client.get("/tasks/INBOX-99")) == (404, "TASK_NOT_FOUND")
    assert error(client.get("/tasks/INBOX-99/history")) == (404, "TASK_NOT_FOUND")
