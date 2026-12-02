"""Projects: registry, keys, repositories, the reserved inbox (docs/design/workflow-model.md 8)."""

import sqlite3

import pytest

from board.main import create_app
from helpers import error, make_wf

APP = {
    "id": "calc", "key": "CALC", "name": "Calculator", "context": "Tiny math library. Code in calc.py.",
    "conventions": ["type hints everywhere"],
    "repos": [{
        "name": "calc", "path": "C:/work/calc", "default_branch": "main",
        "setup": ["python -m venv .venv"], "test_command": ".venv/Scripts/python -m pytest",
    }],
}


def project(client, **fields):
    r = client.post("/projects", json={**APP, **fields})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- registry ----------

def test_create_get_list_project(client):
    p = project(client)
    assert p["version"] == 1 and p["repos"] == APP["repos"] and p["workflows"] == {}
    assert (p["goal"], p["strategy"], p["feedback"]) == ("", "", "")
    assert client.get("/projects/calc").json() == p
    project(client, id="web", key="WEB", name="Web", repos=[])
    assert [x["id"] for x in client.get("/projects").json()] == ["calc", "inbox", "web"]


def test_project_with_several_repos(client):
    repos = [
        {"name": "mao", "path": "C:/p/mao"},
        {"name": "mao-server", "path": "C:/p/mao-server", "default_branch": "main"},
        {"name": "mao-dashboard", "path": "C:/p/mao-dashboard"},
    ]
    p = project(client, id="mao", key="MAO", repos=repos)
    assert [r["name"] for r in p["repos"]] == ["mao", "mao-server", "mao-dashboard"]
    assert p["repos"][0] == {"name": "mao", "path": "C:/p/mao", "default_branch": None, "setup": [], "test_command": ""}


@pytest.mark.parametrize("field, value", [
    ("id", "Calc"), ("id", "-calc"), ("id", "x" * 33), ("name", " "), ("name", "two\nlines"),
    ("context", "x" * 1001), ("conventions", ["x" * 601]), ("goal", "x" * 4001),
    ("repos", [{"name": "calc", "path": "relative/path"}]),
    ("repos", [{"name": "Calc", "path": "/srv/c"}]),
    ("repos", [{"name": "a", "path": "/a"}, {"name": "a", "path": "/b"}]),
    ("repos", [{"name": "a", "path": "/a", "setup": ["x" * 501]}]),
])
def test_project_validation(client, field, value):
    r = client.post("/projects", json={**APP, field: value})
    assert r.status_code == 422, (field, value)


def test_duplicate_project(client):
    project(client)
    assert error(client.post("/projects", json=APP)) == (409, "PROJECT_EXISTS")


def test_update_project(client):
    project(client)
    p = client.patch("/projects/calc", json={"context": "new", "goal": "fast math"}).json()
    assert p["context"] == "new" and p["goal"] == "fast math" and p["version"] == 2
    assert client.patch("/projects/calc", json={"context": "new"}).json()["version"] == 2
    p = client.patch("/projects/calc", json={"repos": [{"name": "calc2", "path": "/srv/calc2"}]}).json()
    assert [r["name"] for r in p["repos"]] == ["calc2"] and p["version"] == 3
    assert error(client.patch("/projects/calc", json={"name": "x", "expected_version": 1})) == (409, "VERSION_CONFLICT")
    assert client.patch("/projects/calc", json={"name": None}).status_code == 422
    assert client.patch("/projects/calc", json={"id": "other"}).status_code == 422  # id is fixed
    assert error(client.patch("/projects/nope", json={"name": "x"})) == (404, "PROJECT_NOT_FOUND")
    kinds = [(e["type"], sorted(e["changes"])) for e in client.get("/events", params={"subject": "project"}).json()]
    assert kinds == [("created", []), ("updated", ["context", "goal"]), ("updated", ["repos"])]


def test_delete_project(client):
    project(client)
    project(client, id="web", key="WEB", repos=[])
    make_wf(client, project_id="calc")
    assert error(client.delete("/projects/calc")) == (409, "PROJECT_HAS_WORKFLOWS")
    assert client.delete("/projects/web").status_code == 204
    assert error(client.get("/projects/web")) == (404, "PROJECT_NOT_FOUND")


def test_workflow_counts(client):
    project(client)
    make_wf(client, project_id="calc")
    make_wf(client, project_id="calc")
    assert client.get("/projects/calc").json()["workflows"] == {"draft": 2}


# ---------- keys ----------

def test_key_is_required_and_uppercased(client):
    body = {k: v for k, v in APP.items() if k != "key"}
    assert client.post("/projects", json=body).status_code == 422
    assert project(client, key="calc")["key"] == "CALC"


@pytest.mark.parametrize("key", ["C", "CALCULA", "1CALC", "CA-LC", "TK", "tk"])
def test_key_format_and_reserved(client, key):
    assert client.post("/projects", json={**APP, "key": key}).status_code == 422


def test_key_must_be_unique(client):
    project(client)
    r = client.post("/projects", json={**APP, "id": "calc2"})
    assert error(r) == (409, "PROJECT_KEY_EXISTS") and r.json()["error"]["project_id"] == "calc"


def test_key_cannot_be_patched(client):
    project(client)
    assert error(client.patch("/projects/calc", json={"key": "NEW"})) == (422, "VALIDATION_ERROR")


# ---------- inbox ----------

def test_inbox_exists(client):
    p = client.get("/projects/inbox").json()
    assert (p["key"], p["name"], p["repos"], p["version"]) == ("INBOX", "Inbox", [], 1)
    assert p["context"].startswith("Catch-all for work that fits no project. Discouraged")


def test_inbox_is_read_only(client):
    r = client.patch("/projects/inbox", json={"name": "Mine"})
    assert error(r) == (409, "PROJECT_RESERVED")
    assert error(client.delete("/projects/inbox")) == (409, "PROJECT_RESERVED")
    assert error(client.post("/projects", json={**APP, "id": "inbox", "key": "INB"})) == (409, "PROJECT_EXISTS")


def test_inbox_survives_restart_unchanged(tmp_path):
    from fastapi.testclient import TestClient

    path = tmp_path / "db.sqlite"
    with TestClient(create_app(path)) as c:
        first = c.get("/projects/inbox").json()
    with TestClient(create_app(path)) as c:
        assert c.get("/projects/inbox").json() == first


def test_other_project_with_inbox_key_fails_startup(tmp_path):
    path = tmp_path / "db.sqlite"
    create_app(path)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DELETE FROM projects WHERE id = 'inbox'")
        conn.execute("INSERT INTO projects (id, key, name, version, created_at, updated_at) VALUES ('box', 'INBOX', 'Box', 1, 'x', 'x')")
    conn.close()
    with pytest.raises(RuntimeError, match="used by project box"):
        create_app(path)
