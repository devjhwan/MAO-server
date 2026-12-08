"""Workflows: creation, states, criteria, caps, dependencies, risks, lead
(docs/design/workflow-model.md 4, 5)."""

import pytest

from board.core import config
from helpers import (
    CRITERIA, ask, error, get_wf, make_task, make_wf, resolve, review, reviewer_seen, running_wf, transition, tstate,
)

REPO_PROJECT = {
    "id": "mao", "key": "MAO", "name": "MAO",
    "repos": [{"name": "server", "path": "/p/server"}, {"name": "dash", "path": "/p/dash"}],
}


@pytest.fixture
def mao(client):
    assert client.post("/projects", json=REPO_PROJECT).status_code == 201
    return "mao"


def finish_criteria(client, wf_id, nums=(1, 2, 3)):
    for n in nums:
        assert client.post(f"/workflows/{wf_id}/criteria/{n}/claim", json={"evidence": f"check {n} ok"}).status_code == 200
        assert review(client, wf_id, n).status_code == 200


# ---------- creation ----------

def test_create_workflow(client, mao):
    wf = make_wf(client, project_id=mao, title="Simulation frame", intent="build the frame\nplease",
                 goal="a frame models plug into", repos=[{"repo": "server"}], criteria=CRITERIA)
    assert wf["id"] == "MAO-W1" and wf["state"] == "draft" and wf["version"] == 1
    assert wf["intent"] == "build the frame\nplease" and wf["repos"] == [{"repo": "server", "branch": None, "base": None, "worktree": None,
                                                                             "merged_commit": None, "merged_at": None}]
    assert [(c["num"], c["text"], c["state"]) for c in wf["criteria"]] == [(1, CRITERIA[0], "unmet"), (2, CRITERIA[1], "unmet"), (3, CRITERIA[2], "unmet")]
    assert wf["progress"] == {"met": 0, "total": 3} and wf["tasks"] == [] and wf["open_requests"] == []
    assert make_wf(client, project_id=mao)["id"] == "MAO-W2"
    assert client.get("/workflows/mao-w1").json()["id"] == "MAO-W1"


@pytest.mark.parametrize("body, code", [
    ({"repos": [{"repo": "nope"}]}, (422, "UNKNOWN_REPO")),
    ({"repos": [{"repo": "server"}, {"repo": "server"}]}, (422, "INVALID_REPOS")),
    ({"project_id": "nope"}, (422, "UNKNOWN_PROJECT")),
    ({"depends": ["MAO-W9"]}, (404, "WORKFLOW_NOT_FOUND")),
    ({"intent": " "}, (422, "VALIDATION_ERROR")),
    ({"criteria": ["a"] * 8}, (422, "VALIDATION_ERROR")),
])
def test_create_validation(client, mao, body, code):
    r = client.post("/workflows", json={"project_id": mao, "title": "t", "intent": "i", **body})
    assert error(r) == code


def test_list_workflows_hides_legacy_and_filters(client, mao):
    make_wf(client, project_id=mao)
    running_wf(client)
    assert [w["state"] for w in client.get("/workflows").json()] == ["draft", "in_progress"]
    assert [w["id"] for w in client.get("/workflows", params={"project_id": mao}).json()] == ["MAO-W1"]
    assert [w["id"] for w in client.get("/workflows", params={"state": "in_progress"}).json()] == ["INBOX-W1"]
    assert "tasks" not in client.get("/workflows").json()[0]


def test_patch_workflow(client, mao):
    wf = make_wf(client, project_id=mao)
    r = client.patch(f"/workflows/{wf['id']}", json={"title": "new", "lead_risks": ["slow tests"], "small": True})
    assert r.json()["title"] == "new" and r.json()["lead_risks"] == ["slow tests"] and r.json()["small"] is True
    assert client.patch(f"/workflows/{wf['id']}", json={"intent": "x"}).status_code == 422  # never changes
    ev = client.get(f"/workflows/{wf['id']}/events").json()
    assert [e["type"] for e in ev] == ["created", "updated"] and set(ev[1]["changes"]) == {"title", "lead_risks", "small"}


def test_depends_cycle_rejected(client, mao):
    a = make_wf(client, project_id=mao)["id"]
    b = make_wf(client, project_id=mao, depends=[a])["id"]
    assert error(client.patch(f"/workflows/{a}", json={"depends": [b]})) == (422, "DEPENDENCY_CYCLE")
    assert error(client.patch(f"/workflows/{a}", json={"depends": [a]})) == (422, "INVALID_DEPENDS")


# ---------- states ----------

def test_start_needs_three_to_seven_criteria(client):
    wf = make_wf(client, criteria=["only one"])
    assert error(transition(client, wf["id"], "start")) == (422, "CRITERIA_COUNT")
    client.put(f"/workflows/{wf['id']}/criteria", json={"criteria": [f"c{i}" for i in range(8)]})
    assert error(transition(client, wf["id"], "start")) == (422, "CRITERIA_COUNT")
    client.put(f"/workflows/{wf['id']}/criteria", json={"criteria": CRITERIA})
    r = transition(client, wf["id"], "start").json()
    assert r["state"] == "in_progress" and r["started_at"] is not None and r["open_requests"] == []


@pytest.mark.parametrize("small", [False, True])
def test_start_from_draft_whatever_small_is(client, small):
    wf = make_wf(client, small=small, criteria=CRITERIA)
    r = transition(client, wf["id"], "start").json()
    assert (r["state"], r["small"]) == ("in_progress", small)
    assert error(client.patch(f"/workflows/{wf['id']}", json={"small": not small})) == (409, "INVALID_STATE")


def test_there_is_no_start_approval(client):
    wf = make_wf(client, criteria=CRITERIA)
    assert error(transition(client, wf["id"], "submit")) == (422, "VALIDATION_ERROR")
    assert error(client.get("/workflows", params={"state": "awaiting_approval"})) == (422, "VALIDATION_ERROR")
    assert error(ask(client, wf["id"], kind="interpretation")) == (422, "VALIDATION_ERROR")
    after = get_wf(client, wf["id"])
    assert after["state"] == "draft" and after["open_requests"] == []


def test_hold_and_resume(client):
    wf = running_wf(client)
    assert error(transition(client, wf["id"], "hold")) == (422, "REASON_REQUIRED")
    r = transition(client, wf["id"], "hold", reason="other work first").json()
    assert (r["state"], r["held_from"], r["hold_reason"]) == ("on_hold", "in_progress", "other work first")
    r = transition(client, wf["id"], "resume").json()
    assert (r["state"], r["held_from"], r["hold_reason"]) == ("in_progress", None, None)
    assert error(transition(client, wf["id"], "resume")) == (409, "INVALID_TRANSITION")


def test_verification_flow(client):
    wf = running_wf(client)
    t = make_task(client, wf["id"])
    assert error(transition(client, wf["id"], "submit_verification", evidence="all good")) == (409, "CRITERIA_NOT_MET")
    finish_criteria(client, wf["id"])
    assert error(transition(client, wf["id"], "submit_verification", evidence="all good")) == (409, "TASKS_OPEN")
    tstate(client, t["id"], "in_progress")
    tstate(client, t["id"], "done", note="done fine")
    assert error(transition(client, wf["id"], "submit_verification")) == (422, "EVIDENCE_REQUIRED")
    ok = "integration review: no issues"
    assert error(transition(client, wf["id"], "submit_verification", evidence=ok)) == (422, "REVIEWER_REQUIRED")
    # rev-1 reviewed the criteria, but has made no call since the last approval
    assert error(transition(client, wf["id"], "submit_verification", evidence=ok, reviewer="rev-1")) == (
        422, "REVIEWER_NOT_SEEN")
    reviewer_seen(client, wf["id"], "int-1")
    r = transition(client, wf["id"], "submit_verification", evidence=ok, reviewer="reviewer/int-1").json()
    assert r["state"] == "awaiting_verification" and r["verify_requested_at"] is not None
    assert not any(x["code"] == "lead_lost" for x in r["risks"])  # the lead waits for the human: not lost
    [req] = r["open_requests"]
    assert req["kind"] == "verification" and req["payload"] == {"integration_review": ok, "reviewer": "int-1"}
    assert error(resolve(client, req["id"], "withdraw")) == (422, "INVALID_DECISION")
    assert error(resolve(client, req["id"], "reject")) == (422, "ANSWER_REQUIRED")
    resolve(client, req["id"], "reject", answer="the log is empty")
    assert get_wf(client, wf["id"])["state"] == "in_progress"
    req = transition(client, wf["id"], "submit_verification", evidence="fixed", reviewer="int-1").json()["open_requests"][0]
    resolve(client, req["id"], "approve")
    done = get_wf(client, wf["id"])
    assert done["state"] == "done" and done["done_at"] is not None
    assert error(make_task_raw(client, wf["id"])) == (409, "WORKFLOW_CLOSED")


def make_task_raw(client, wf_id):
    return client.post(f"/workflows/{wf_id}/tasks", json={"title": "late"})


def test_abandon_withdraws_requests(client):
    wf = running_wf(client)
    q = ask(client, wf["id"], kind="question", question="which db?").json()
    assert error(transition(client, wf["id"], "abandon")) == (422, "REASON_REQUIRED")
    r = transition(client, wf["id"], "abandon", reason="not needed").json()
    assert r["state"] == "abandoned" and r["abandon_reason"] == "not needed" and r["open_requests"] == []
    assert client.get(f"/requests/{q['id']}").json()["state"] == "withdrawn"
    assert error(transition(client, wf["id"], "hold", reason="x")) == (409, "INVALID_TRANSITION")


# ---------- criteria ----------

def test_criteria_locked_after_start(client):
    wf = running_wf(client)
    assert error(client.put(f"/workflows/{wf['id']}/criteria", json={"criteria": CRITERIA})) == (409, "CRITERIA_LOCKED")


def test_claim_and_review(client):
    wf = running_wf(client)
    base = f"/workflows/{wf['id']}/criteria"
    assert error(review(client, wf["id"], 1)) == (409, "INVALID_CRITERION_STATE")
    r = client.post(f"{base}/1/claim", json={"evidence": "pytest tests/test_loop.py passed"}).json()
    assert r["criteria"][0]["state"] == "in_review" and r["criteria"][0]["evidence"].startswith("pytest")
    assert r["criteria"][0]["reviewed_by"] is None
    assert error(client.post(f"{base}/1/claim", json={"evidence": "again"})) == (409, "INVALID_CRITERION_STATE")
    assert error(review(client, wf["id"], 1, "reject")) == (422, "NOTES_REQUIRED")
    r = review(client, wf["id"], 1, "reject", reviewer="rev-a", notes="only 10 steps ran").json()
    c = r["criteria"][0]
    assert (c["state"], c["review_notes"], c["rejected_count"], c["reviewed_by"]) == ("unmet", "only 10 steps ran", 1, "rev-a")
    assert {"code": "review_rejected", "count": 1, "message": "criteria reviews rejected 1 time(s)"} in r["risks"]
    client.post(f"{base}/1/claim", json={"evidence": "100 steps"})
    r = review(client, wf["id"], 1, reviewer="rev-b").json()
    assert r["criteria"][0]["state"] == "met" and r["progress"] == {"met": 1, "total": 3}
    assert r["criteria"][0]["reviewed_by"] == "rev-b"
    ev = client.get("/events", params={"workflow_id": wf["id"], "subject": "criterion"}).json()[-1]
    assert (ev["type"], ev["meta"]) == ("approved", {"reviewer": "rev-b"})
    assert error(client.post(f"{base}/9/claim", json={"evidence": "x"})) == (404, "CRITERION_NOT_FOUND")


# ---------- caps and dependencies ----------

def test_capacity_total(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_ACTIVE_WORKFLOWS", 2)
    running_wf(client)
    running_wf(client)
    wf = make_wf(client, small=True, criteria=CRITERIA)
    assert error(transition(client, wf["id"], "start")) == (409, "CAPACITY")


def test_capacity_per_repo(client, mao):
    running_wf(client, project_id=mao, repos=[{"repo": "server"}])
    other = make_wf(client, project_id=mao, small=True, criteria=CRITERIA, repos=[{"repo": "server"}])
    r = transition(client, other["id"], "start")
    assert error(r) == (409, "CAPACITY") and r.json()["error"]["repo"] == "server"
    free = make_wf(client, project_id=mao, small=True, criteria=CRITERIA, repos=[{"repo": "dash"}])
    assert transition(client, free["id"], "start").status_code == 200


def test_capacity_checked_on_start_and_resume(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_ACTIVE_WORKFLOWS", 1)
    first = running_wf(client)
    wf = make_wf(client, criteria=CRITERIA)
    assert error(transition(client, wf["id"], "start")) == (409, "CAPACITY")
    assert get_wf(client, wf["id"])["state"] == "draft"
    transition(client, first["id"], "hold", reason="pause")
    assert transition(client, wf["id"], "start").json()["state"] == "in_progress"
    assert error(transition(client, first["id"], "resume")) == (409, "CAPACITY")
    transition(client, wf["id"], "hold", reason="pause")
    assert transition(client, first["id"], "resume").json()["state"] == "in_progress"


def test_depends_must_be_done(client):
    first = running_wf(client)
    wf = make_wf(client, small=True, criteria=CRITERIA, depends=[first["id"]])
    r = transition(client, wf["id"], "start")
    assert error(r) == (409, "DEPENDS_NOT_DONE") and r.json()["error"]["pending"] == [first["id"]]


# ---------- awaiting_human ----------

def test_blocking_question_pauses_workflow(client):
    wf = running_wf(client)
    q = ask(client, wf["id"], kind="question", question="sqlite or postgres?", blocking=True).json()
    assert get_wf(client, wf["id"])["state"] == "awaiting_human"
    resolve(client, q["id"], "answer", answer="sqlite", verbatim="sqlite로 가자")
    assert get_wf(client, wf["id"])["state"] == "in_progress"


def test_start_with_an_open_blocking_question_waits_for_the_human(client):
    wf = make_wf(client, criteria=CRITERIA)
    q = ask(client, wf["id"], kind="question", question="which db?", blocking=True).json()
    assert get_wf(client, wf["id"])["state"] == "draft"
    assert transition(client, wf["id"], "start").json()["state"] == "awaiting_human"
    resolve(client, q["id"], "answer", answer="sqlite", verbatim="sqlite")
    assert get_wf(client, wf["id"])["state"] == "in_progress"


# ---------- lead and risks ----------

def test_lead_and_heartbeat(client, clock):
    wf = running_wf(client)
    assert any(r["code"] == "lead_lost" for r in wf["risks"])
    assert error(client.post(f"/workflows/{wf['id']}/heartbeat", json={"session_id": "s-1"})) == (409, "LEAD_MISMATCH")
    r = client.post(f"/workflows/{wf['id']}/lead", json={"session_id": "s-1"}).json()
    assert r["lead"] == {"session_id": "s-1", "hook_session_id": None, "heartbeat_at": "2026-01-01T00:00:00Z"}
    assert not any(x["code"] == "lead_lost" for x in r["risks"])
    clock.advance(config.LEAD_LOST_SECONDS + 1)
    assert any(x["code"] == "lead_lost" for x in get_wf(client, wf["id"])["risks"])
    hb = client.post(f"/workflows/{wf['id']}/heartbeat", json={"session_id": "s-1"})
    assert hb.json() == {"session_id": "s-1", "heartbeat_at": "2026-01-01T00:05:01Z"}
    assert not any(x["code"] == "lead_lost" for x in get_wf(client, wf["id"])["risks"])
    assert get_wf(client, wf["id"])["lead"]["hook_session_id"] is None  # the app session id binds nothing


def test_lead_lost_only_while_the_lead_should_be_working(client, clock):
    """Waiting on the human is not a lost lead; back in in_progress it gets LEAD_LOST_SECONDS again."""
    wf = running_wf(client)

    def lost():
        return any(x["code"] == "lead_lost" for x in get_wf(client, wf["id"])["risks"])

    client.post(f"/workflows/{wf['id']}/lead", json={"session_id": "s-1"})
    q = ask(client, wf["id"], kind="question", question="sqlite or postgres?", blocking=True).json()
    clock.advance(config.LEAD_LOST_SECONDS + 1)
    assert get_wf(client, wf["id"])["state"] == "awaiting_human" and not lost()
    resolve(client, q["id"], "answer", answer="sqlite", verbatim="sqlite로 가자")
    assert get_wf(client, wf["id"])["state"] == "in_progress" and not lost()  # silence counts from the return
    clock.advance(config.LEAD_LOST_SECONDS + 1)
    assert lost()


def test_first_hook_heartbeat_binds_the_hook_session(client, clock):
    wf = running_wf(client)
    url = f"/workflows/{wf['id']}/heartbeat"
    client.post(f"/workflows/{wf['id']}/lead", json={"session_id": "local_app"})
    clock.advance(10)
    assert client.post(url, json={"session_id": "cc-1"}, headers={"X-Actor": "lead:x"}).status_code == 200
    lead = get_wf(client, wf["id"])["lead"]
    assert lead == {"session_id": "local_app", "hook_session_id": "cc-1", "heartbeat_at": "2026-01-01T00:00:10Z"}
    ev = client.get("/events", params={"workflow_id": wf["id"], "subject": "session"}).json()[-1]
    assert (ev["subject_id"], ev["type"], ev["changes"]) == ("cc-1", "hook_bound", {"lead_hook_session_id": [None, "cc-1"]})
    assert client.post(url, json={"session_id": "cc-1"}).status_code == 200
    assert client.post(url, json={"session_id": "local_app"}).status_code == 200
    r = client.post(url, json={"session_id": "cc-2"})
    assert error(r) == (409, "LEAD_MISMATCH") and r.json()["error"]["hook_session_id"] == "cc-1"
    # a new lead unbinds the hook session; the next heartbeat binds the new one
    r = client.post(f"/workflows/{wf['id']}/lead", json={"session_id": "local_app2"}).json()
    assert r["lead"]["hook_session_id"] is None
    assert client.post(url, json={"session_id": "cc-2"}).status_code == 200
    assert error(client.post(url, json={"session_id": "cc-1"})) == (409, "LEAD_MISMATCH")
    assert get_wf(client, wf["id"])["lead"]["hook_session_id"] == "cc-2"


def test_review_needs_a_reviewer_seen_after_the_claim(client):
    wf = running_wf(client)
    base = f"/workflows/{wf['id']}/criteria"
    r = client.post(f"{base}/1/review", json={"verdict": "approve"})
    assert error(r) == (422, "VALIDATION_ERROR")
    reviewer_seen(client, wf["id"], "early")  # before the claim: does not count
    client.post(f"{base}/1/claim", json={"evidence": "ok"})
    assert error(review(client, wf["id"], 1, reviewer="early", seen=False)) == (422, "REVIEWER_NOT_SEEN")
    # the lead's own calls, or another agent type with the same id, do not count
    client.post("/events/tool", json={"workflow_id": wf["id"], "session_id": "s", "agent_id": "lead/x1", "tool": "Read", "ok": True})
    assert error(review(client, wf["id"], 1, reviewer="x1", seen=False)) == (422, "REVIEWER_NOT_SEEN")
    other = running_wf(client)
    reviewer_seen(client, other["id"], "elsewhere")  # another workflow's reviewer
    assert error(review(client, wf["id"], 1, reviewer="elsewhere", seen=False)) == (422, "REVIEWER_NOT_SEEN")
    reviewer_seen(client, wf["id"], "early")
    r = review(client, wf["id"], 1, reviewer="reviewer/early", seen=False).json()
    assert r["criteria"][0]["reviewed_by"] == "early"


# ---------- workflow repos: branch, base, merge ----------

def test_set_repo_branch_and_base(client, mao):
    wf = running_wf(client, project_id=mao, repos=[{"repo": "server"}])
    url = f"/workflows/{wf['id']}/repos"
    body = {"branch": f"mao/{wf['id']}", "base": "main", "worktree": "C:/h/server"}
    r = client.patch(f"{url}/server", json=body).json()
    assert r["repos"] == [{"repo": "server", "branch": f"mao/{wf['id']}", "base": "main", "worktree": "C:/h/server",
                           "merged_commit": None, "merged_at": None}]
    ev = client.get("/events", params={"workflow_id": wf["id"], "subject": "workflow"}).json()[-1]
    assert ev["type"] == "repo_set" and ev["meta"] == {"repo": "server"} and ev["changes"]["base"] == [None, "main"]
    n = len(client.get("/events", params={"workflow_id": wf["id"]}).json())
    client.patch(f"{url}/server", json=body)  # same values: no event
    assert len(client.get("/events", params={"workflow_id": wf["id"]}).json()) == n
    assert error(client.patch(f"{url}/dash", json=body)) == (404, "REPO_NOT_FOUND")  # no adding repos
    assert error(client.patch(f"{url}/server", json={"branch": "x"})) == (422, "VALIDATION_ERROR")
    assert error(client.patch(f"{url}/server", json={**body, "worktree": "relative"})) == (422, "VALIDATION_ERROR")


def test_repo_merged_only_when_done(client, mao):
    wf = running_wf(client, project_id=mao, repos=[{"repo": "server"}])
    url = f"/workflows/{wf['id']}/repos/server/merged"
    assert error(client.post(url, json={"commit": "abc1234", "base": "main"})) == (409, "NOT_DONE")
    finish_criteria(client, wf["id"])
    reviewer_seen(client, wf["id"], "int")
    req = transition(client, wf["id"], "submit_verification", evidence="ok", reviewer="int").json()["open_requests"][0]
    resolve(client, req["id"], "approve")
    assert error(client.post(url, json={"commit": "not-a-sha", "base": "main"})) == (422, "VALIDATION_ERROR")
    assert error(client.post(f"/workflows/{wf['id']}/repos/dash/merged", json={"commit": "abc1234", "base": "main"})) == (
        404, "REPO_NOT_FOUND")
    [repo] = client.post(url, json={"commit": "abc1234def", "base": "main"}).json()["repos"]
    assert (repo["merged_commit"], repo["base"]) == ("abc1234def", "main") and repo["merged_at"] is not None
    ev = client.get("/events", params={"workflow_id": wf["id"], "subject": "workflow"}).json()[-1]
    assert ev["type"] == "merged" and ev["meta"] == {"repo": "server", "commit": "abc1234def", "base": "main", "branch": None}
    assert error(client.patch(f"/workflows/{wf['id']}/repos/server", json={"branch": "b", "base": "main"})) == (
        409, "WORKFLOW_CLOSED")


def test_stale_risk(client, clock):
    wf = running_wf(client)
    client.post(f"/workflows/{wf['id']}/lead", json={"session_id": "s"})
    clock.advance(config.STALE_SECONDS + 60)
    client.post(f"/workflows/{wf['id']}/heartbeat", json={"session_id": "s"})
    codes = [r["code"] for r in get_wf(client, wf["id"])["risks"]]
    assert codes == ["stale"]
