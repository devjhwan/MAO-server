"""Events record the authenticated token name (docs/design/deploy.md 5.7)."""

import pytest
from fastapi.testclient import TestClient

from board.auth import service
from board.core import config
from board.core.db import Database
from board.main import create_app
from helpers import WF, make_task, make_wf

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
        wf = c.post("/workflows", json=WF, headers=h).json()["id"]
        task = c.post(f"/workflows/{wf}/tasks", json={"title": "a step"}, headers=h).json()["id"]
        hist = c.get(f"/tasks/{task}/history", headers=h).json()
        assert [(e["type"], e["token"], e["actor"]) for e in hist] == [("created", "team-a", "someone-else")]
        events = c.get("/events", params={"workflow_id": wf}, headers=h).json()
        assert [(e["subject"], e["type"], e["token"]) for e in events] == [
            ("workflow", "created", "team-a"), ("task", "created", "team-a")]


def test_auth_off_token_is_null(client):
    wf = make_wf(client)
    t = make_task(client, wf["id"])
    hist = client.get(f"/tasks/{t['id']}/history").json()
    assert [(e["type"], e["token"]) for e in hist] == [("created", None)]
    assert all(e["token"] is None for e in client.get("/events").json())
