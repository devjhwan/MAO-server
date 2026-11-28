"""Projects: registry, task scoping, project-aware claims."""

import json

import pytest

from helpers import error

APP = {
    "id": "calc", "key": "CALC", "name": "Calculator", "repo_path": "C:/work/calc",
    "default_branch": "main", "context": "Tiny math library. Code in calc.py.",
    "setup": ["python -m venv .venv", ".venv/Scripts/pip install pytest"],
    "test_command": ".venv/Scripts/python -m pytest", "conventions": ["type hints everywhere"],
}


def project(client, **fields):
    r = client.post("/projects", json={**APP, **fields})
    assert r.status_code == 201, r.text
    return r.json()


def task(client, **fields):
    r = client.post("/tasks", json={"goal": "do it", "assignee": "coder", **fields})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- registry ----------

def test_create_get_list_project(client):
    p = project(client)
    assert p["version"] == 1 and p["setup"] == APP["setup"] and p["default_branch"] == "main"
    assert client.get("/projects/calc").json() == p
    project(client, id="web", key="WEB", name="Web", repo_path="/srv/web", default_branch=None)
    assert [x["id"] for x in client.get("/projects").json()] == ["calc", "inbox", "web"]
    assert client.get("/projects/web").json()["default_branch"] is None


def test_project_defaults(client):
    r = client.post("/projects", json={"id": "min", "key": "MIN", "name": "Minimal", "repo_path": "/srv/min"})
    p = r.json()
    assert (p["context"], p["setup"], p["test_command"], p["conventions"]) == ("", [], "", [])


@pytest.mark.parametrize("field, value", [
    ("id", "Calc"), ("id", "-calc"), ("id", "x" * 33), ("id", "a b"),
    ("repo_path", "relative/path"), ("name", " "), ("name", "two\nlines"),
    ("context", "x" * 1001), ("setup", ["x" * 501]), ("setup", ["a\nb"]),
    ("test_command", "x" * 201), ("conventions", ["x" * 601]),
])
def test_project_validation(client, field, value):
    r = client.post("/projects", json={**APP, field: value})
    assert r.status_code == 422, (field, value)


def test_duplicate_project(client):
    project(client)
    assert error(client.post("/projects", json=APP)) == (409, "PROJECT_EXISTS")


def test_update_project(client):
    project(client)
    r = client.patch("/projects/calc", json={"test_command": "pytest -q", "default_branch": None})
    p = r.json()
    assert p["test_command"] == "pytest -q" and p["default_branch"] is None and p["version"] == 2
    assert client.patch("/projects/calc", json={"test_command": "pytest -q"}).json()["version"] == 2
    assert error(client.patch("/projects/calc", json={"name": "x", "expected_version": 1})) == (409, "VERSION_CONFLICT")
    assert client.patch("/projects/calc", json={"name": None}).status_code == 422
    assert client.patch("/projects/calc", json={"id": "other"}).status_code == 422  # id is fixed
    assert error(client.patch("/projects/nope", json={"name": "x"})) == (404, "PROJECT_NOT_FOUND")


def test_delete_project(client):
    project(client)
    project(client, id="web", key="WEB", repo_path="/srv/web")
    task(client, project_id="calc")
    assert error(client.delete("/projects/calc")) == (409, "PROJECT_HAS_TASKS")
    assert client.delete("/projects/web").status_code == 204
    assert error(client.get("/projects/web")) == (404, "PROJECT_NOT_FOUND")


# ---------- tasks ----------

def test_task_project_id(client):
    project(client)
    t = task(client, project_id="calc")
    assert t["project_id"] == "calc"
    assert client.get("/tasks/CALC-1/history").json()[0]["changes"]["project_id"] == [None, "calc"]
    assert task(client, project_id="inbox")["project_id"] == "inbox"  # no project fits
    assert error(client.post("/tasks", json={"goal": "x", "assignee": "c"})) == (422, "PROJECT_REQUIRED")
    assert error(client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "nope"})) == (422, "UNKNOWN_PROJECT")


def test_project_id_is_immutable(client):
    project(client)
    task(client, project_id="calc")
    assert client.patch("/tasks/CALC-1", json={"project_id": None}).status_code == 422


def test_blocker_inherits_project_from_dependent(client):
    project(client)
    task(client, project_id="calc")
    blocker = task(client, goal="decide spec", dependents=["CALC-1"])
    assert blocker["project_id"] == "calc" and blocker["id"] == "CALC-2"


def test_escalation_inherits_project(client):
    project(client)
    task(client, project_id="calc", reviewer="reviewer")
    for _ in range(3):
        t = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"}).json()
        client.post("/tasks/CALC-1/status", json={"to": "DONE", "lease_id": t["lease_id"], "artifacts": ["/b"]})
        r = client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "calc"}).json()
        client.post("/tasks/CALC-1/status", json={"to": "TODO", "lease_id": r["lease_id"], "review_notes": "no"})
    esc = client.get("/tasks/CALC-2").json()
    assert esc["goal"].startswith("Resolve repeated review rejection") and esc["project_id"] == "calc"


def test_dependencies_never_cross_projects(client):
    project(client)
    project(client, id="web", key="WEB", repo_path="/srv/web")
    task(client, project_id="calc")   # CALC-1
    task(client, project_id="web")    # WEB-1
    task(client, project_id="inbox")  # INBOX-1
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "web", "depends": ["CALC-1"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY") and r.json()["error"]["other"] == ["CALC-1"]
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "web", "dependents": ["CALC-1"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY")
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "dependents": ["CALC-1", "WEB-1"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY")
    assert error(client.patch("/tasks/WEB-1", json={"depends": ["INBOX-1"]})) == (409, "CROSS_PROJECT_DEPENDENCY")
    assert len(client.get("/tasks").json()) == 3  # nothing created


def test_list_and_board_filter_by_project(client):
    project(client)
    project(client, id="web", key="WEB", repo_path="/srv/web")
    task(client, project_id="calc")
    task(client, project_id="web")
    assert [t["id"] for t in client.get("/tasks", params={"project_id": "web"}).json()] == ["WEB-1"]
    board = client.get("/board", params={"project_id": "calc"}).json()
    assert [t["id"] for t in board["TODO"]] == ["CALC-1"]
    assert len(client.get("/board").json()["TODO"]) == 2


# ---------- claims ----------

def test_claim_is_scoped_to_project(client):
    project(client)
    project(client, id="web", key="WEB", repo_path="/srv/web")
    task(client, project_id="web")    # WEB-1, oldest
    task(client, project_id="calc")   # CALC-1
    task(client, project_id="inbox")  # INBOX-1
    r = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"})
    assert r.json()["id"] == "CALC-1"
    assert client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"}).status_code == 204
    # No project: only inbox tasks, never another project's.
    assert client.post("/tasks/claim-next", json={"assignee": "coder"}).json()["id"] == "INBOX-1"
    assert client.post("/tasks/claim-next", json={"assignee": "coder"}).status_code == 204
    assert error(client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "nope"})) == (422, "UNKNOWN_PROJECT")


def test_review_claim_is_scoped_to_project(client):
    project(client)
    project(client, id="web", key="WEB", repo_path="/srv/web")
    task(client, project_id="web", reviewer="reviewer")
    t = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "web"}).json()
    client.post("/tasks/WEB-1/status", json={"to": "DONE", "lease_id": t["lease_id"], "artifacts": ["/b"]})
    assert client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "calc"}).status_code == 204
    assert client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "web"}).json()["status"] == "REVIEW"


def test_project_survives_restart(tmp_path):
    from fastapi.testclient import TestClient

    from board.main import create_app

    with TestClient(create_app(tmp_path / "db.sqlite")) as c:
        project(c)
        task(c, project_id="calc")
    with TestClient(create_app(tmp_path / "db.sqlite")) as c:
        assert c.get("/projects/calc").json()["name"] == "Calculator"
        assert c.get("/tasks/CALC-1").json()["project_id"] == "calc"


# ---------- wrapper ----------
