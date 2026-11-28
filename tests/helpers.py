"""HTTP helpers shared by the test modules (fixtures live in conftest.py)."""

from datetime import datetime


def make(client, **fields):
    """Create a task (default assignee "w", project "inbox") and return it."""
    r = client.post("/tasks", json={"goal": "do something", "assignee": "w", "project_id": "inbox", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


def claim(client, assignee, **extra):
    return client.post("/tasks/claim-next", json={"assignee": assignee, **extra})


def get(client, task_id):
    return client.get(f"/tasks/{task_id}").json()


def history(client, task_id):
    return client.get(f"/tasks/{task_id}/history").json()


def error(r):
    return r.status_code, r.json()["error"]["code"]


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))
