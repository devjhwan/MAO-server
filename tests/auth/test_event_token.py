"""History events record the authenticated token name (docs/design/deploy.md 5.7)."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from board.auth import service
from board.core import config
from board.core.db import Database
from board.main import create_app
from helpers import make

ADMIN_ENV = "a" * 32


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN_ENV)


def add_token(db_path, name, scope):
    with Database(db_path).transaction(write=True) as conn:
        return service.create_token(conn, name, scope)[1]


def test_auth_on_event_has_token_name(auth_on, tmp_path):
    db_path = tmp_path / "t.db"
    app = create_app(db_path)
    token = add_token(db_path, "team-a", "write")
    with TestClient(app) as c:
        h = {**bearer(token), "X-Actor": "someone-else"}
        r = c.post("/tasks", json={"goal": "g", "assignee": "w", "project_id": "inbox"}, headers=h)
        assert r.status_code == 201, r.text
        task_id = r.json()["id"]
        hist = c.get(f"/tasks/{task_id}/history", headers=h).json()
        assert [(e["type"], e["token"], e["actor"]) for e in hist] == [("created", "team-a", "someone-else")]
        events = c.get("/events", params={"task_id": task_id}, headers=h).json()
        assert [(e["type"], e["token"]) for e in events] == [("created", "team-a")]


def test_auth_on_lease_sweep_writes_null(auth_on, tmp_path, clock):
    db_path = tmp_path / "t.db"
    app = create_app(db_path)
    token = add_token(db_path, "team-a", "write")
    with TestClient(app) as c:
        h = bearer(token)
        r = c.post("/tasks", json={"goal": "g", "assignee": "w", "project_id": "inbox"}, headers=h)
        task_id = r.json()["id"]
        r = c.post("/tasks/claim-next", json={"assignee": "w", "lease_seconds": 30}, headers=h)
        assert r.status_code == 200, r.text
        clock.advance(60)
        # A write by the token triggers the sweep (before_write) in its request.
        r = c.post("/tasks", json={"goal": "g2", "assignee": "w", "project_id": "inbox"}, headers=h)
        assert r.status_code == 201, r.text
        hist = c.get(f"/tasks/{task_id}/history", headers=h).json()
        assert [(e["type"], e["token"]) for e in hist] == [
            ("created", "team-a"), ("claimed", "team-a"), ("lease_expired", None)]


def test_auth_off_token_is_null(client):
    t = make(client)
    hist = client.get(f"/tasks/{t['id']}/history").json()
    assert [(e["type"], e["token"]) for e in hist] == [("created", None)]
    assert all(e["token"] is None for e in client.get("/events").json())


OLD_TASK_EVENTS = """
CREATE TABLE task_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    type    TEXT NOT NULL,
    actor   TEXT,
    version INTEGER NOT NULL,
    changes TEXT NOT NULL,
    meta    TEXT,
    at      TEXT NOT NULL
);
INSERT INTO task_events (task_id, type, actor, version, changes, meta, at)
VALUES ('X-1', 'created', 'old', 1, '{}', NULL, '2026-01-01T00:00:00Z');
"""


def test_old_db_without_column_gets_it(tmp_path):
    db_path = tmp_path / "old.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(OLD_TASK_EVENTS)
    with TestClient(create_app(db_path)) as c:
        events = c.get("/events").json()
        assert [(e["actor"], e["token"]) for e in events if e["task_id"] == "X-1"] == [("old", None)]
        t = make(c)
        assert c.get(f"/tasks/{t['id']}/history").json()[0]["token"] is None
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(task_events)")}
        assert "token" in cols
    finally:
        conn.close()
