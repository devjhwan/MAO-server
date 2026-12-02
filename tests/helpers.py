"""HTTP helpers shared by the test modules (fixtures live in conftest.py)."""

from datetime import datetime

WF = {"project_id": "inbox", "title": "do something", "intent": "please do something"}
CRITERIA = ["the loop runs", "the state is saved", "the log is written"]


def make_wf(client, **fields):
    """Create a draft workflow (default project "inbox") and return it."""
    r = client.post("/workflows", json={**WF, **fields})
    assert r.status_code == 201, r.text
    return r.json()


def transition(client, wf_id, action, **extra):
    return client.post(f"/workflows/{wf_id}/transition", json={"action": action, **extra})


def running_wf(client, **fields):
    """A small workflow with three criteria, started (in_progress)."""
    wf = make_wf(client, small=True, criteria=CRITERIA, **fields)
    r = transition(client, wf["id"], "start")
    assert r.status_code == 200, r.text
    return r.json()


def make_task(client, wf_id, **fields):
    r = client.post(f"/workflows/{wf_id}/tasks", json={"title": "a step", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def tstate(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/state", json={"to": to, **extra})


def ask(client, wf_id, **body):
    return client.post(f"/workflows/{wf_id}/requests", json=body)


def resolve(client, request_id, decision, **extra):
    return client.post(f"/requests/{request_id}/resolve", json={"decision": decision, **extra})


def get_wf(client, wf_id):
    return client.get(f"/workflows/{wf_id}").json()


def get(client, task_id):
    return client.get(f"/tasks/{task_id}").json()


def history(client, task_id):
    return client.get(f"/tasks/{task_id}/history").json()


def error(r):
    return r.status_code, r.json()["error"]["code"]


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))
