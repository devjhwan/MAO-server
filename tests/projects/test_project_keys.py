"""Project keys (required, immutable, unique), startup backfill and the reserved inbox project."""

import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from board.core import config
from board.main import create_app
from board.projects.keys import derive_key
from helpers import error

APP = {"id": "calc", "key": "CALC", "name": "Calculator", "repo_path": "C:/work/calc"}

# projects table as it was before `key` existed.
OLD_PROJECTS = """
CREATE TABLE projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, repo_path TEXT NOT NULL, default_branch TEXT,
    context TEXT NOT NULL DEFAULT '', setup TEXT NOT NULL DEFAULT '[]', test_command TEXT NOT NULL DEFAULT '',
    conventions TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


def old_db(path, *projects):
    """Pre-key DB with the given (id, repo_path, created_at) projects, all at version 3."""
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript(OLD_PROJECTS)
        for project_id, repo_path, created in projects:
            conn.execute(
                "INSERT INTO projects (id, name, repo_path, version, created_at, updated_at) VALUES (?, ?, ?, 3, ?, ?)",
                (project_id, project_id.title(), repo_path, created, created),
            )
    conn.close()
    return path


def start(path):
    with TestClient(create_app(path)) as c:
        return {p["id"]: p for p in c.get("/projects").json()}


def rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT id, key, version, updated_at FROM projects ORDER BY id").fetchall()
    finally:
        conn.close()


# ---------- key on create ----------

def test_key_is_required(client):
    body = {k: v for k, v in APP.items() if k != "key"}
    r = client.post("/projects", json=body)
    assert error(r) == (422, "VALIDATION_ERROR")
    assert r.json()["error"]["details"][0]["field"] == "key"


def test_key_is_uppercased_and_returned(client):
    r = client.post("/projects", json={**APP, "key": "ca1"})
    assert r.status_code == 201 and r.json()["key"] == "CA1"
    assert client.get("/projects/calc").json()["key"] == "CA1"
    assert [p["key"] for p in client.get("/projects").json()] == ["CA1", "INBOX"]


@pytest.mark.parametrize("key", ["C", "ABCDEFG", "1AB", "A-B", "A B", "", "\u00c4B", 12])
def test_key_format(client, key):
    r = client.post("/projects", json={**APP, "key": key})
    assert error(r) == (422, "VALIDATION_ERROR"), key
    assert r.json()["error"]["details"][0]["field"] == "key"


@pytest.mark.parametrize("key", ["AB", "ABCDEF", "A1"])
def test_key_length_bounds_ok(client, key):
    assert client.post("/projects", json={**APP, "key": key}).status_code == 201


@pytest.mark.parametrize("key", ["TK", "tk"])
def test_key_tk_is_reserved(client, key):
    r = client.post("/projects", json={**APP, "key": key})
    assert error(r) == (422, "VALIDATION_ERROR")
    d = r.json()["error"]["details"][0]
    assert d["field"] == "key" and d["message"] == "key TK is reserved"


def test_key_must_be_unique(client):
    assert client.post("/projects", json=APP).status_code == 201
    r = client.post("/projects", json={**APP, "id": "calc2", "key": "calc"})
    assert error(r) == (409, "PROJECT_KEY_EXISTS")
    assert r.json()["error"]["field"] == "key" and r.json()["error"]["project_id"] == "calc"
    r = client.post("/projects", json={**APP, "id": "other", "key": "INBOX"})
    assert error(r) == (409, "PROJECT_KEY_EXISTS") and r.json()["error"]["project_id"] == "inbox"
    assert error(client.get("/projects/calc2")) == (404, "PROJECT_NOT_FOUND")


def test_key_cannot_be_patched(client):
    client.post("/projects", json=APP)
    r = client.patch("/projects/calc", json={"key": "NEW"})
    assert error(r) == (422, "VALIDATION_ERROR")
    p = client.get("/projects/calc").json()
    assert p["key"] == "CALC" and p["version"] == 1


# ---------- inbox ----------

def test_inbox_exists(client):
    p = client.get("/projects/inbox").json()
    assert (p["key"], p["name"], p["repo_path"], p["default_branch"]) == ("INBOX", "Inbox", "", None)
    assert (p["setup"], p["test_command"], p["conventions"], p["version"]) == ([], "", [], 1)
    assert p["context"].startswith("Catch-all for tasks that fit no project. Discouraged")
    assert [x["id"] for x in client.get("/projects").json()] == ["inbox"]


def test_inbox_is_read_only(client):
    r = client.patch("/projects/inbox", json={"name": "Mine"})
    assert error(r) == (409, "PROJECT_RESERVED")
    assert r.json()["error"]["message"] == "project inbox is reserved" and "field" not in r.json()["error"]
    assert error(client.delete("/projects/inbox")) == (409, "PROJECT_RESERVED")
    assert error(client.post("/projects", json={**APP, "id": "inbox", "key": "INB"})) == (409, "PROJECT_EXISTS")
    assert client.get("/projects/inbox").json()["version"] == 1


def test_inbox_survives_restart_unchanged(tmp_path):
    first = start(tmp_path / "db.sqlite")["inbox"]
    assert start(tmp_path / "db.sqlite")["inbox"] == first


def test_user_project_named_inbox_fails_startup(tmp_path):
    path = old_db(tmp_path / "old.db", ("inbox", "C:/work/inbox", "2026-01-01T00:00:00Z"))
    with pytest.raises(RuntimeError, match="project id inbox is reserved"):
        create_app(path)
    assert [(i, k) for i, k, _, _ in rows(path)] == [("inbox", None)]  # no key filled in


def test_other_project_with_inbox_key_fails_startup(tmp_path):
    path = tmp_path / "db.sqlite"
    start(path)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DELETE FROM projects WHERE id = 'inbox'")
        conn.execute(
            "INSERT INTO projects (id, key, name, repo_path, version, created_at, updated_at)"
            " VALUES ('box', 'INBOX', 'Box', '/srv/box', 1, 'x', 'x')"
        )
    conn.close()
    with pytest.raises(RuntimeError, match="used by project box"):
        create_app(path)


# ---------- derive_key ----------

@pytest.mark.parametrize("project_id, key", [
    ("mao-server", "MS"), ("multi-agent-orchestration", "MAO"), ("calc", "CALC"),
    ("frontend", "FRONTE"), ("3d-viewer", "P3V"), ("tk", "TK2"), ("calc-api", "CA"),
    ("a", "AX"), ("a--b", "AB"),
])
def test_derive_key_examples(project_id, key):
    assert derive_key(project_id, set()) == key


def test_derive_key_skips_taken():
    assert derive_key("calc-api", {"CA"}) == "CA2"
    assert derive_key("calc-api", {"CA", "CA2"}) == "CA3"
    assert derive_key("frontend", {"FRONTE"}) == "FRONT2"
    assert derive_key("tk", {"TK2"}) == "TK3"


# ---------- backfill ----------

def test_backfill_without_env_derives_keys(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "PROJECT_KEYS", "")
    path = old_db(
        tmp_path / "old.db",
        ("mao-server", "C:/r/ms", "2026-01-01T00:00:00Z"),
        ("multi-agent-orchestration", "C:/r/mao", "2026-01-02T00:00:00Z"),
        ("calc-api", "C:/r/ca", "2026-01-03T00:00:00Z"),
        ("ca", "C:/r/ca2", "2026-01-04T00:00:00Z"),  # derives CA too, but is newer
    )
    with caplog.at_level(logging.WARNING, logger="mao"):
        projects = start(path)
    keys = {i: p["key"] for i, p in projects.items()}
    assert keys == {"mao-server": "MS", "multi-agent-orchestration": "MAO", "calc-api": "CA", "ca": "CA2", "inbox": "INBOX"}
    assert "project mao-server got derived key MS; set MAO_PROJECT_KEYS to choose" in caplog.text
    # Backfill is not a user change: version and updated_at are untouched.
    assert [(i, v, u) for i, _, v, u in rows(path) if i != "inbox"] == [
        ("ca", 3, "2026-01-04T00:00:00Z"), ("calc-api", 3, "2026-01-03T00:00:00Z"),
        ("mao-server", 3, "2026-01-01T00:00:00Z"), ("multi-agent-orchestration", 3, "2026-01-02T00:00:00Z"),
    ]


def test_backfill_with_env(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "PROJECT_KEYS", "mao-server=srv, multi-agent-orchestration=MAO,ghost=GH")
    path = old_db(
        tmp_path / "old.db",
        ("s-r-v", "C:/r/srv", "2026-01-01T00:00:00Z"),  # older, not listed: derives SRV but env owns it
        ("mao-server", "C:/r/ms", "2026-01-02T00:00:00Z"),
        ("multi-agent-orchestration", "C:/r/mao", "2026-01-03T00:00:00Z"),
    )
    with caplog.at_level(logging.WARNING, logger="mao"):
        projects = start(path)
    assert {i: p["key"] for i, p in projects.items()} == {
        "s-r-v": "SRV2", "mao-server": "SRV", "multi-agent-orchestration": "MAO", "inbox": "INBOX",
    }
    assert "unknown project ghost ignored" in caplog.text
    assert "mao-server got derived key" not in caplog.text
    assert all(v == 3 for i, _, v, _ in rows(path) if i != "inbox")
    # Keys are fixed once filled: a later env is ignored.
    monkeypatch.setattr(config, "PROJECT_KEYS", "mao-server=OTHER")
    assert start(path)["mao-server"]["key"] == "SRV"


def test_backfilled_db_enforces_unique_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_KEYS", "")
    path = old_db(tmp_path / "old.db", ("mao-server", "C:/r/ms", "2026-01-01T00:00:00Z"))
    with TestClient(create_app(path)) as c:
        r = c.post("/projects", json={**APP, "key": "MS"})
        assert error(r) == (409, "PROJECT_KEY_EXISTS") and r.json()["error"]["project_id"] == "mao-server"
    conn = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE projects SET key = 'MS' WHERE id = 'inbox'")
    conn.close()


@pytest.mark.parametrize("env, reason", [
    ("mao-server=M", "must match"),
    ("mao-server=1AB", "must match"),
    ("mao-server=TOOLONG", "must match"),
    ("mao-server=TK", "is reserved"),
    ("mao-server=INBOX", "already used by project inbox"),
    ("mao-server=MS,calc=ms", "already used by project mao-server"),
    ("mao-server", "bad entry"),
    ("mao-server=MS,mao-server=MX", "listed twice"),
])
def test_bad_env_fails_startup(tmp_path, monkeypatch, env, reason):
    monkeypatch.setattr(config, "PROJECT_KEYS", env)
    path = old_db(
        tmp_path / "old.db",
        ("mao-server", "C:/r/ms", "2026-01-01T00:00:00Z"),
        ("calc", "C:/r/calc", "2026-01-02T00:00:00Z"),
    )
    with pytest.raises(RuntimeError, match=reason) as exc:
        create_app(path)
    assert "MAO_PROJECT_KEYS" in str(exc.value)
    # Nothing was filled in and inbox was not created.
    assert [(i, k) for i, k, _, _ in rows(path)] == [("calc", None), ("mao-server", None)]
