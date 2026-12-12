import itertools
from datetime import datetime, timedelta, timezone

import pytest
from fakes import FakeGitHub, FakeRoutines
from fastapi.testclient import TestClient

from board.core import clock as server_clock
from board.core import config
from board.flow import engine as engine_module
from board.flow.engine import Engine
from board.main import create_app

ADMIN = "admin-token-" + "x" * 32


@pytest.fixture
def github():
    return FakeGitHub()


@pytest.fixture
def routines():
    return FakeRoutines()


@pytest.fixture
def app(tmp_path, monkeypatch, github, routines):
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN)
    monkeypatch.setattr(config, "QA_REPO", "me/qa")
    monkeypatch.setenv("MAO_ROUTINE_TOKEN", "routine-secret")
    return create_app(tmp_path / "test.db", github, routines)


@pytest.fixture
def client(app):
    """An admin client. The worker thread is not started; tests call `engine.tick()`."""
    return TestClient(app, headers={"Authorization": f"Bearer {ADMIN}"})


@pytest.fixture
def engine(app, github, routines, monkeypatch):
    """Branches are named claude/job-<job>-<n>, with n counting from 1."""
    count = itertools.count(1)
    monkeypatch.setattr(engine_module, "new_branch", lambda job: f"claude/job-{job['id']}-{next(count)}")
    return Engine(app.state.db, github, routines)


@pytest.fixture
def lab(client):
    r = client.post("/projects", json={"id": "lab", "name": "Lab", "repo": "me/lab", "routine_id": "trig_1"})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def add(client, lab):
    """add(title, **fields) registers a job and returns its id."""
    def run(title="Add divide", **fields):
        body = {"project_id": "lab", "title": title, "request": "Please add it", "criteria": ["it works"],
                "light": True, **fields}
        r = client.post("/jobs", json=body)
        assert r.status_code == 201, r.text
        return r.json()["id"]
    return run


@pytest.fixture
def job(client):
    return lambda job_id: client.get(f"/jobs/{job_id}").json()


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        def advance(self, **kw):
            self.now += timedelta(**kw)
    c = Clock()
    monkeypatch.setattr(server_clock, "utcnow", lambda: c.now)
    return c
