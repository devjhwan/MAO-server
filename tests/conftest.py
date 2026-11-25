import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.main import create_app
from app.service import common
from mao_mcp.config import Settings
from mao_mcp.orchestrator import OrchestratorCore


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.db")) as c:
        yield c


@pytest.fixture
def server_url(tmp_path):
    """A real uvicorn server on a free port, for true concurrent requests."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(tmp_path / "live.db"), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


class Clock:
    """Controllable replacement for the server clock (app.service.common.utcnow)."""

    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(common, "utcnow", c)
    return c


@pytest.fixture
def orch(server_url):
    o = OrchestratorCore(Settings(url=server_url, role="orchestrator", actor="boss"))
    yield o
    o.close()
