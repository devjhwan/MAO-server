"""Projects: registry, task scoping, project-aware claims, wrapper tools."""

import json

import pytest

from mao_mcp.config import Settings
from mao_mcp.core import OrchestratorCore, ToolFailure, WorkerCore

APP = {
    "id": "calc", "name": "Calculator", "repo_path": "C:/work/calc",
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


def error(r):
    return r.status_code, r.json()["error"]["code"]


# ---------- registry ----------

def test_create_get_list_project(client):
    p = project(client)
    assert p["version"] == 1 and p["setup"] == APP["setup"] and p["default_branch"] == "main"
    assert client.get("/projects/calc").json() == p
    project(client, id="web", name="Web", repo_path="/srv/web", default_branch=None)
    assert [x["id"] for x in client.get("/projects").json()] == ["calc", "web"]
    assert client.get("/projects/web").json()["default_branch"] is None


def test_project_defaults(client):
    r = client.post("/projects", json={"id": "min", "name": "Minimal", "repo_path": "/srv/min"})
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
    project(client, id="web", repo_path="/srv/web")
    task(client, project_id="calc")
    assert error(client.delete("/projects/calc")) == (409, "PROJECT_HAS_TASKS")
    assert client.delete("/projects/web").status_code == 204
    assert error(client.get("/projects/web")) == (404, "PROJECT_NOT_FOUND")


# ---------- tasks ----------

def test_task_project_id(client):
    project(client)
    t = task(client, project_id="calc")
    assert t["project_id"] == "calc"
    assert client.get("/tasks/TK-0001/history").json()[0]["changes"]["project_id"] == [None, "calc"]
    assert task(client)["project_id"] is None  # unscoped
    assert error(client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "nope"})) == (422, "UNKNOWN_PROJECT")


def test_project_id_is_immutable(client):
    project(client)
    task(client, project_id="calc")
    assert client.patch("/tasks/TK-0001", json={"project_id": None}).status_code == 422


def test_blocker_inherits_project_from_dependent(client):
    project(client)
    task(client, project_id="calc")
    blocker = task(client, goal="decide spec", dependents=["TK-0001"])
    assert blocker["project_id"] == "calc"


def test_escalation_inherits_project(client):
    project(client)
    task(client, project_id="calc", reviewer="reviewer")
    for _ in range(3):
        t = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"}).json()
        client.post("/tasks/TK-0001/status", json={"to": "DONE", "lease_id": t["lease_id"], "artifacts": ["/b"]})
        r = client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "calc"}).json()
        client.post("/tasks/TK-0001/status", json={"to": "TODO", "lease_id": r["lease_id"], "review_notes": "no"})
    esc = client.get("/tasks/TK-0002").json()
    assert esc["goal"].startswith("Resolve repeated review rejection") and esc["project_id"] == "calc"


def test_dependencies_never_cross_projects(client):
    project(client)
    project(client, id="web", repo_path="/srv/web")
    task(client, project_id="calc")  # TK-0001
    task(client, project_id="web")   # TK-0002
    task(client)                     # TK-0003 unscoped
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "web", "depends": ["TK-0001"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY") and r.json()["error"]["other"] == ["TK-0001"]
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "project_id": "web", "dependents": ["TK-0001"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY")
    r = client.post("/tasks", json={"goal": "x", "assignee": "c", "dependents": ["TK-0001", "TK-0002"]})
    assert error(r) == (409, "CROSS_PROJECT_DEPENDENCY")
    assert error(client.patch("/tasks/TK-0002", json={"depends": ["TK-0003"]})) == (409, "CROSS_PROJECT_DEPENDENCY")
    assert len(client.get("/tasks").json()) == 3  # nothing created


def test_list_and_board_filter_by_project(client):
    project(client)
    project(client, id="web", repo_path="/srv/web")
    task(client, project_id="calc")
    task(client, project_id="web")
    assert [t["id"] for t in client.get("/tasks", params={"project_id": "web"}).json()] == ["TK-0002"]
    board = client.get("/board", params={"project_id": "calc"}).json()
    assert [t["id"] for t in board["TODO"]] == ["TK-0001"]
    assert len(client.get("/board").json()["TODO"]) == 2


# ---------- claims ----------

def test_claim_is_scoped_to_project(client):
    project(client)
    project(client, id="web", repo_path="/srv/web")
    task(client, project_id="web")   # TK-0001, oldest
    task(client, project_id="calc")  # TK-0002
    task(client)                     # TK-0003 unscoped
    r = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"})
    assert r.json()["id"] == "TK-0002"
    assert client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "calc"}).status_code == 204
    # No project: only unscoped tasks, never another project's.
    assert client.post("/tasks/claim-next", json={"assignee": "coder"}).json()["id"] == "TK-0003"
    assert client.post("/tasks/claim-next", json={"assignee": "coder"}).status_code == 204
    assert error(client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "nope"})) == (422, "UNKNOWN_PROJECT")


def test_review_claim_is_scoped_to_project(client):
    project(client)
    project(client, id="web", repo_path="/srv/web")
    task(client, project_id="web", reviewer="reviewer")
    t = client.post("/tasks/claim-next", json={"assignee": "coder", "project_id": "web"}).json()
    client.post("/tasks/TK-0001/status", json={"to": "DONE", "lease_id": t["lease_id"], "artifacts": ["/b"]})
    assert client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "calc"}).status_code == 204
    assert client.post("/tasks/claim-next", json={"assignee": "reviewer", "project_id": "web"}).json()["status"] == "REVIEW"


def test_project_survives_restart(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(tmp_path / "db.sqlite")) as c:
        project(c)
        task(c, project_id="calc")
    with TestClient(create_app(tmp_path / "db.sqlite")) as c:
        assert c.get("/projects/calc").json()["name"] == "Calculator"
        assert c.get("/tasks/TK-0001").json()["project_id"] == "calc"


def test_legacy_db_gets_project_column(tmp_path):
    import sqlite3

    from app.db import Database

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:  # tasks table from before projects existed
        conn.execute(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, num INTEGER NOT NULL UNIQUE, status TEXT NOT NULL, "
            "assignee TEXT, goal TEXT NOT NULL, context TEXT NOT NULL, input_files TEXT NOT NULL, "
            "constraints TEXT NOT NULL, acceptance_criteria TEXT NOT NULL, version INTEGER NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
    Database(path)
    with sqlite3.connect(path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "project_id" in cols and "projects" in tables


# ---------- wrapper ----------

@pytest.fixture
def orch(server_url):
    o = OrchestratorCore(Settings(url=server_url, role="orchestrator", actor="boss"))
    yield o
    o.close()


def test_orchestrator_project_tools(orch):
    assert orch.list_projects() == "(no projects)"
    out = orch.create_project("calc", "Calculator", "C:/work/calc", context="math", setup=["pip install pytest"])
    assert out == "Created project calc: Calculator (C:/work/calc)"
    assert orch.list_projects() == "calc: Calculator (C:/work/calc)"
    assert json.loads(orch.get_project("calc"))["setup"] == ["pip install pytest"]
    assert orch.update_project("calc", test_command="pytest") == "Updated project calc: Calculator (C:/work/calc) (version 2)"
    with pytest.raises(ToolFailure, match="no fields"):
        orch.update_project("calc")
    with pytest.raises(ToolFailure, match="not updatable: id"):
        orch.update_project("calc", id="x")
    with pytest.raises(ToolFailure, match="PROJECT_EXISTS"):
        orch.create_project("calc", "Again", "C:/x")


def test_orchestrator_tasks_with_project(orch):
    orch.create_project("calc", "Calculator", "C:/work/calc")
    orch.create_project("web", "Web", "/srv/web")
    assert orch.create_task("add multiply", "coder", project_id="calc") == \
        "Created TK-0001 <calc> TODO [MEDIUM] coder: add multiply"
    orch.create_task("add page", "coder", project_id="web")
    assert orch.list_tasks(project_id="web") == "TK-0002 <web> TODO [MEDIUM] coder: add page"
    board = orch.get_board(project_id="calc")
    assert "TODO (1)" in board and "TK-0002" not in board
    with pytest.raises(ToolFailure, match="UNKNOWN_PROJECT"):
        orch.create_task("x", "coder", project_id="nope")


def test_worker_claims_its_project_and_sees_context(server_url, orch):
    orch.create_project("calc", **{k: v for k, v in APP.items() if k != "id"})
    orch.create_project("web", "Web", "/srv/web")
    orch.create_task("web work", "coder", project_id="web")
    orch.create_task("calc work", "coder", project_id="calc")
    s = Settings(url=server_url, role="worker", assignee="coder", project="calc", actor="coder-1")
    w = WorkerCore(s, heartbeat_interval=1000.0)
    try:
        out = w.claim_next()
        assert out.startswith("Claimed TK-0002.")
        view = json.loads(out.split("\n", 1)[1])
        assert view["project"] == {k: v for k, v in APP.items()}
        assert "version" not in view["project"]
        assert json.loads(w.current_task())["project"]["test_command"] == APP["test_command"]
        w.release("test")
        w2 = WorkerCore(Settings(url=server_url, role="worker", assignee="coder", project="calc"), heartbeat_interval=1000.0)
        try:
            w2.claim_next()
            w2.complete(["/b"])
            assert w2.claim_next() == "No task available for assignee 'coder' in project 'calc'."
        finally:
            w2.close()
    finally:
        w.close()


def test_worker_view_without_project_has_no_project_block(server_url, orch):
    orch.create_task("loose", "coder")
    w = WorkerCore(Settings(url=server_url, role="worker", assignee="coder"), heartbeat_interval=1000.0)
    try:
        assert "project" not in json.loads(w.claim_next().split("\n", 1)[1])
    finally:
        w.close()


def test_settings_read_mao_project():
    s = Settings.from_env({"MAO_ROLE": "worker", "MAO_ASSIGNEE": "coder", "MAO_PROJECT": "calc"})
    assert s.project == "calc"
    assert Settings.from_env({"MAO_ROLE": "worker", "MAO_ASSIGNEE": "coder"}).project is None
