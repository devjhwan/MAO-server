"""Dispatcher switch and heartbeat, and the orchestrator tools for them."""

import pytest

from app import config

WORKER = {"instance": "coder-a1", "project_id": "calc", "role": "coder", "pid": 12, "started": "2026-01-01T00:00:00"}


def test_defaults_off_and_not_alive(client):
    assert client.get("/dispatcher").json() == {
        "enabled": False, "alive": False, "last_seen": None, "updated_at": None, "updated_by": None, "workers": [],
    }


def test_switch_records_who_and_when(client, clock):
    d = client.put("/dispatcher", json={"enabled": True}, headers={"X-Actor": "orchestrator"}).json()
    assert d["enabled"] is True and d["updated_by"] == "orchestrator" and d["updated_at"] == "2026-01-01T00:00:00Z"
    assert client.put("/dispatcher", json={"enabled": False}).json()["enabled"] is False
    assert client.get("/dispatcher").json()["enabled"] is False


def test_heartbeat_marks_alive_and_returns_switch(client, clock):
    client.put("/dispatcher", json={"enabled": True})
    d = client.post("/dispatcher/heartbeat", json={"workers": [WORKER]}).json()
    assert d["enabled"] is True and d["alive"] is True and d["workers"] == [WORKER]
    assert client.post("/dispatcher/heartbeat", json={}).json()["workers"] == []


def test_stale_heartbeat_is_not_alive(client, clock):
    client.post("/dispatcher/heartbeat", json={"workers": [WORKER]})
    clock.advance(config.DISPATCHER_STALE_SECONDS)
    assert client.get("/dispatcher").json()["alive"] is True
    clock.advance(1)
    d = client.get("/dispatcher").json()
    assert d["alive"] is False and d["workers"] == []  # old list isn't shown as running


@pytest.mark.parametrize("body", [
    {"enabled": "maybe"}, {}, {"enabled": True, "extra": 1},
])
def test_switch_validation(client, body):
    assert client.put("/dispatcher", json=body).status_code == 422


@pytest.mark.parametrize("worker", [
    {**WORKER, "pid": "x"}, {**WORKER, "project_id": "Bad Id"}, {k: v for k, v in WORKER.items() if k != "role"},
])
def test_heartbeat_validation(client, worker):
    assert client.post("/dispatcher/heartbeat", json={"workers": [worker]}).status_code == 422


def test_heartbeat_list_limit(client):
    workers = [{**WORKER, "instance": f"w{i}"} for i in range(config.DISPATCHER_MAX_WORKERS_LISTED + 1)]
    assert client.post("/dispatcher/heartbeat", json={"workers": workers}).status_code == 422


def test_switch_survives_restart(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(tmp_path / "d.db")) as c:
        c.put("/dispatcher", json={"enabled": True})
    with TestClient(create_app(tmp_path / "d.db")) as c:
        assert c.get("/dispatcher").json()["enabled"] is True


# ---------- orchestrator tools ----------

def test_orchestrator_dispatcher_tools(orch):
    out = orch.get_dispatcher()
    assert out.splitlines()[0] == "Dispatcher switch: OFF; process: NOT RUNNING (no dispatcher process reporting)"
    assert "workers running: 0" in out
    out = orch.set_dispatcher(True)
    assert out.startswith("Dispatcher switch: ON;") and "by boss" in out


def test_orchestrator_sees_running_workers(orch, server_url):
    import httpx

    httpx.post(f"{server_url}/dispatcher/heartbeat", json={"workers": [WORKER]})
    out = orch.get_dispatcher()
    assert "process: running" in out and "workers running: 1" in out
    assert "  coder-a1 <calc> coder (pid 12)" in out
