"""Requests to the human (docs/design/workflow-model.md 6)."""

import pytest

from helpers import ask, error, get_wf, make_task, make_wf, resolve, running_wf, tstate

PROJECT = {"id": "mao", "key": "MAO", "name": "MAO", "repos": [{"name": "server", "path": "/p/server"}]}


@pytest.fixture
def wf(client):
    assert client.post("/projects", json=PROJECT).status_code == 201
    return running_wf(client, project_id="mao", repos=[{"repo": "server"}])["id"]


def test_question_answer(client, wf):
    assert error(ask(client, wf, kind="question")) == (422, "QUESTION_REQUIRED")
    q = ask(client, wf, kind="question", question="sqlite or postgres?").json()
    assert (q["kind"], q["blocking"], q["state"], q["project_id"]) == ("question", False, "open", "mao")
    assert error(resolve(client, q["id"], "answer", verbatim="sqlite")) == (422, "ANSWER_REQUIRED")
    assert error(resolve(client, q["id"], "answer", answer="sqlite")) == (422, "VERBATIM_REQUIRED")
    assert error(resolve(client, q["id"], "approve", verbatim="ok")) == (422, "INVALID_DECISION")
    r = resolve(client, q["id"], "answer", answer="sqlite", verbatim="sqlite로").json()
    assert (r["state"], r["answer"], r["verbatim"]) == ("answered", "sqlite", "sqlite로")
    assert error(resolve(client, q["id"], "answer", answer="x", verbatim="again")) == (409, "REQUEST_CLOSED")


def test_inbox_lists_open_requests(client, wf):
    a = ask(client, wf, kind="question", question="a?").json()
    ask(client, wf, kind="question", question="b?")
    resolve(client, a["id"], "withdraw")
    assert [r["payload"]["question"] for r in client.get("/requests", params={"state": "open"}).json()] == ["b?"]
    assert len(client.get("/requests", params={"project_id": "mao"}).json()) == 2
    assert [r["payload"]["question"] for r in get_wf(client, wf)["open_requests"]] == ["b?"]


def test_repo_request_for_known_and_new_repo(client, wf):
    assert error(ask(client, wf, kind="repo", repo={"name": "server"})) == (409, "REPO_ALREADY_ADDED")
    assert error(ask(client, wf, kind="repo", repo={"name": "app"})) == (422, "REPO_PATH_REQUIRED")
    r = ask(client, wf, kind="repo", repo={"name": "app", "path": "/p/app"}, blocking=True).json()
    assert r["blocking"] is False and r["payload"] == {"repo": {"name": "app", "path": "/p/app"}, "new_to_project": True}
    assert get_wf(client, wf)["state"] == "in_progress"  # never blocks
    resolve(client, r["id"], "approve", verbatim="만들었어")
    assert [x["repo"] for x in get_wf(client, wf)["repos"]] == ["app", "server"]
    assert [x["name"] for x in client.get("/projects/mao").json()["repos"]] == ["server", "app"]


def test_criteria_change_is_human_only_and_applied(client, wf):
    r = ask(client, wf, kind="criteria_change", changes=[{"num": 2, "text": "state saves to sqlite"}, {"num": 3}],
            reason="log moved to another workflow")
    req = r.json()
    assert req["blocking"] is True and req["payload"]["reason"] == "log moved to another workflow"
    w = get_wf(client, wf)
    assert w["state"] == "awaiting_human"
    assert [c["discussing"] for c in w["criteria"]] == [False, True, True]
    assert error(resolve(client, req["id"], "approve", verbatim="ok")) == (422, "CRITERIA_COUNT")  # would leave 2
    r = ask(client, wf, kind="criteria_change", changes=[{"num": 2, "text": "state saves to sqlite"}, {"text": "a new one"}])
    resolve(client, req["id"], "reject")
    resolve(client, r.json()["id"], "approve")
    w = get_wf(client, wf)
    assert w["state"] == "in_progress"
    assert [(c["num"], c["text"], c["state"]) for c in w["criteria"]] == [
        (1, "the loop runs", "unmet"), (2, "state saves to sqlite", "unmet"), (3, "the log is written", "unmet"),
        (4, "a new one", "unmet")]


def test_criteria_change_validation(client, wf):
    assert error(ask(client, wf, kind="criteria_change")) == (422, "CHANGES_REQUIRED")
    assert error(ask(client, wf, kind="criteria_change", changes=[{"num": 9, "text": "x"}])) == (422, "UNKNOWN_CRITERION")
    assert error(ask(client, wf, kind="criteria_change", changes=[{}])) == (422, "INVALID_CHANGE")
    draft = make_wf(client, criteria=["a", "b", "c"])
    assert error(ask(client, draft["id"], kind="criteria_change", changes=[{"num": 1, "text": "x"}])) == (409, "INVALID_STATE")


def test_withdraw_rules(client, wf):
    q = ask(client, wf, kind="question", question="?", blocking=True).json()
    assert get_wf(client, wf)["state"] == "awaiting_human"
    resolve(client, q["id"], "withdraw")
    assert get_wf(client, wf)["state"] == "in_progress"


def test_request_on_task_of_other_workflow(client, wf):
    other = running_wf(client)
    t = make_task(client, other["id"])
    assert error(ask(client, wf, kind="question", question="?", task_id=t["id"])) == (422, "UNKNOWN_TASK")
    t2 = make_task(client, wf)
    assert ask(client, wf, kind="question", question="?", task_id=t2["id"].lower()).json()["task_id"] == t2["id"]


def test_requests_are_events(client, wf):
    q = ask(client, wf, kind="question", question="?").json()
    resolve(client, q["id"], "answer", answer="a", verbatim="a")
    ev = [(e["subject"], e["subject_id"], e["type"]) for e in client.get("/events", params={"subject": "request"}).json()]
    assert ev == [("request", str(q["id"]), "opened"), ("request", str(q["id"]), "resolved")]


def test_unknown_request(client):
    assert error(client.get("/requests/42")) == (404, "REQUEST_NOT_FOUND")
    assert tstate  # imported helper kept for symmetry
