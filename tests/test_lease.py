"""Leases (claim / heartbeat / expiry / fencing) and artifacts."""

import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, service
from app.main import create_app


def make(client, **fields):
    body = {"goal": "do something", "assignee": "w", **fields}
    r = client.post("/tasks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


def claim(client, assignee="w", **extra):
    r = client.post("/tasks/claim-next", json={"assignee": assignee, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def heartbeat(client, task_id, lease_id, **extra):
    return client.post(f"/tasks/{task_id}/heartbeat", json={"lease_id": lease_id, **extra})


def history(client, task_id):
    return client.get(f"/tasks/{task_id}/history").json()


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


class Clock:
    """Controllable replacement for service._utcnow."""

    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(service, "_utcnow", c)
    return c


# ---------- granting ----------

def test_claim_grants_default_lease(client, clock):
    make(client)
    t = claim(client)
    assert t["status"] == "IN_PROGRESS"
    assert t["lease_id"]
    assert parse(t["lease_expires_at"]) == clock.now + timedelta(seconds=config.LEASE_DEFAULT_SECONDS)
    assert t["lease_expired_count"] == 0


def test_claim_with_custom_lease_seconds(client, clock):
    make(client)
    t = claim(client, lease_seconds=30)
    assert parse(t["lease_expires_at"]) == clock.now + timedelta(seconds=30)


def test_manual_start_grants_lease(client, clock):
    make(client)
    r = status(client, "TK-0001", "IN_PROGRESS", lease_seconds=60)
    assert r.status_code == 200, r.text
    assert r.json()["lease_id"]
    assert parse(r.json()["lease_expires_at"]) == clock.now + timedelta(seconds=60)


@pytest.mark.parametrize("seconds", [config.LEASE_MIN_SECONDS - 1, config.LEASE_MAX_SECONDS + 1])
def test_lease_seconds_out_of_range_rejected(client, seconds):
    make(client)
    r = client.post("/tasks/claim-next", json={"assignee": "w", "lease_seconds": seconds})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "lease_seconds"
    assert client.get("/tasks/TK-0001").json()["status"] == "TODO"


def test_todo_task_has_no_lease(client):
    t = make(client)
    assert t["lease_id"] is None
    assert t["lease_expires_at"] is None


def test_lease_recorded_in_meta_not_changes(client):
    make(client)
    t = claim(client)
    ev = history(client, "TK-0001")[-1]
    assert ev["type"] == "claimed"
    assert ev["meta"]["lease_id"] == t["lease_id"]
    assert ev["meta"]["lease_expires_at"] == t["lease_expires_at"]
    assert not any(k.startswith("lease_") for k in ev["changes"])


# ---------- heartbeat ----------

def test_heartbeat_extends_without_version_or_event(client, clock):
    make(client)
    t = claim(client, lease_seconds=60)
    events_before = len(history(client, "TK-0001"))
    clock.advance(50)
    r = heartbeat(client, "TK-0001", t["lease_id"], lease_seconds=60)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "task_id": "TK-0001",
        "lease_id": t["lease_id"],
        "lease_expires_at": service._fmt(clock.now + timedelta(seconds=60)),
    }
    after = client.get("/tasks/TK-0001").json()
    assert after["version"] == t["version"]
    assert after["lease_expires_at"] == r.json()["lease_expires_at"]
    assert len(history(client, "TK-0001")) == events_before

    clock.advance(50)  # past the original expiry, within the extended one
    make(client)  # any write runs the expiry check
    assert client.get("/tasks/TK-0001").json()["status"] == "IN_PROGRESS"


def test_heartbeat_with_wrong_lease_id(client):
    make(client)
    claim(client)
    r = heartbeat(client, "TK-0001", "not-the-lease")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"
    assert r.json()["error"]["status"] == "IN_PROGRESS"


def test_heartbeat_on_non_in_progress_task(client):
    make(client)
    r = heartbeat(client, "TK-0001", "anything")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"
    assert r.json()["error"]["status"] == "TODO"


def test_heartbeat_missing_task(client):
    r = heartbeat(client, "TK-9999", "x")
    assert r.status_code == 404


def test_heartbeat_after_expiry_is_lease_lost(client, clock):
    """Even before the sweeper runs, a late heartbeat must not revive the lease."""
    make(client)
    t = claim(client, lease_seconds=30)
    clock.advance(31)
    r = heartbeat(client, "TK-0001", t["lease_id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"
    assert client.get("/tasks/TK-0001").json()["status"] == "TODO"


# ---------- expiry ----------

def test_expired_lease_returns_task_to_todo(client, clock):
    make(client, assignee="coder")
    t = claim(client, "coder", lease_seconds=30)
    clock.advance(30)  # expiry is inclusive
    make(client)  # write triggers the check
    after = client.get("/tasks/TK-0001").json()
    assert after["status"] == "TODO"
    assert after["assignee"] == "coder"
    assert after["lease_id"] is None
    assert after["lease_expires_at"] is None
    assert after["lease_expired_count"] == 1
    assert after["version"] == t["version"] + 1

    ev = history(client, "TK-0001")[-1]
    assert ev["type"] == "lease_expired"
    assert ev["actor"] == "system"
    assert ev["changes"]["status"] == ["IN_PROGRESS", "TODO"]
    assert ev["changes"]["lease_expired_count"] == [0, 1]
    assert ev["meta"] == {"lease_id": t["lease_id"], "expired_at": t["lease_expires_at"]}


def test_not_expired_before_deadline(client, clock):
    make(client)
    claim(client, lease_seconds=30)
    clock.advance(29)
    make(client)
    assert client.get("/tasks/TK-0001").json()["status"] == "IN_PROGRESS"


def test_expired_task_can_be_reclaimed_with_new_lease(client, clock):
    make(client, assignee="coder")
    first = claim(client, "coder", lease_seconds=30)
    clock.advance(31)
    second = claim(client, "coder")  # claim-next itself runs the expiry check
    assert second["id"] == "TK-0001"
    assert second["lease_id"] != first["lease_id"]
    assert second["lease_expired_count"] == 1


def test_expiry_count_accumulates(client, clock):
    make(client)
    for _ in range(3):
        claim(client, lease_seconds=10)
        clock.advance(11)
    make(client)
    assert client.get("/tasks/TK-0001").json()["lease_expired_count"] == 3


def test_expired_task_keeps_priority_order_in_queue(client, clock):
    make(client, priority="LOW")
    make(client, priority="HIGH")
    t = claim(client, lease_seconds=10)
    assert t["id"] == "TK-0002"
    clock.advance(11)
    assert claim(client)["id"] == "TK-0002"


def test_background_sweeper_expires_without_writes(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(config, "LEASE_SWEEP_SECONDS", 0.05)
    with TestClient(create_app(tmp_path / "sweep.db")) as c:
        make(c)
        claim(c, lease_seconds=10)
        clock.advance(11)
        deadline = time.monotonic() + 5
        while c.get("/tasks/TK-0001").json()["status"] != "TODO":
            assert time.monotonic() < deadline, "sweeper did not expire the lease"
            time.sleep(0.05)


# ---------- fencing on status change ----------

def test_complete_with_current_lease(client):
    make(client)
    t = claim(client)
    r = status(client, "TK-0001", "DONE", lease_id=t["lease_id"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "DONE"
    assert r.json()["lease_id"] is None
    assert r.json()["lease_expires_at"] is None


def test_stale_lease_cannot_complete_after_reclaim(client, clock):
    make(client, assignee="coder")
    old = claim(client, "coder", lease_seconds=10)
    clock.advance(11)
    new = claim(client, "coder")
    r = status(client, "TK-0001", "DONE", lease_id=old["lease_id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"
    after = client.get("/tasks/TK-0001").json()
    assert after["status"] == "IN_PROGRESS"
    assert after["lease_id"] == new["lease_id"]


def test_stale_lease_cannot_release(client, clock):
    make(client)
    old = claim(client, lease_seconds=10)
    clock.advance(11)
    r = status(client, "TK-0001", "TODO", lease_id=old["lease_id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"


def test_status_change_without_lease_id_is_allowed(client):
    """Humans/orchestrators may omit lease_id (documented; agents should always send it)."""
    make(client)
    claim(client)
    r = status(client, "TK-0001", "DONE")
    assert r.status_code == 200
    assert r.json()["status"] == "DONE"


@pytest.mark.parametrize("to", ["TODO", "DONE"])
def test_leaving_in_progress_drops_lease(client, to):
    make(client)
    t = claim(client)
    r = status(client, "TK-0001", to, lease_id=t["lease_id"])
    assert r.status_code == 200
    assert r.json()["lease_id"] is None
    assert r.json()["lease_expires_at"] is None


def test_pause_drops_lease(client):
    make(client)
    make(client)
    claim(client)  # TK-0001
    r = client.patch("/tasks/TK-0001", json={"depends": ["TK-0002"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PAUSED"
    assert r.json()["lease_id"] is None


def test_reclaim_after_release_gets_fresh_lease(client):
    make(client)
    first = claim(client)
    status(client, "TK-0001", "TODO", lease_id=first["lease_id"])
    second = claim(client)
    assert second["lease_id"] and second["lease_id"] != first["lease_id"]
    assert second["lease_expired_count"] == 0


def test_startup_gives_legacy_in_progress_tasks_a_lease(tmp_path):
    db = tmp_path / "legacy.db"
    with TestClient(create_app(db)) as c:
        make(c)
        claim(c)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tasks SET lease_id = NULL, lease_expires_at = NULL")
    conn.commit()
    conn.close()
    with TestClient(create_app(db)) as c:
        t = c.get("/tasks/TK-0001").json()
        assert t["status"] == "IN_PROGRESS"
        assert t["lease_id"]
        assert t["lease_expires_at"]


# ---------- artifacts ----------

def test_artifacts_default_empty(client):
    assert make(client)["artifacts"] == []


def test_artifacts_saved_with_done(client):
    make(client)
    t = claim(client)
    arts = ["C:/out/report.md", "/home/me/out.txt", "https://example.com/pr/1", "s3://b/k"]
    r = status(client, "TK-0001", "DONE", lease_id=t["lease_id"], artifacts=arts)
    assert r.status_code == 200, r.text
    assert r.json()["artifacts"] == arts
    ev = history(client, "TK-0001")[-1]
    assert ev["changes"]["artifacts"] == [[], arts]


def test_artifacts_via_patch(client):
    make(client)
    r = client.patch("/tasks/TK-0001", json={"artifacts": ["file:///tmp/a"]})
    assert r.status_code == 200, r.text
    assert r.json()["artifacts"] == ["file:///tmp/a"]


def test_artifacts_not_saved_when_transition_fails(client):
    make(client)
    r = status(client, "TK-0001", "DONE", artifacts=["C:/out/x"])  # TODO -> DONE not allowed
    assert r.status_code == 409
    assert client.get("/tasks/TK-0001").json()["artifacts"] == []


def test_artifacts_not_saved_on_lease_lost(client, clock):
    make(client)
    old = claim(client, lease_seconds=10)
    clock.advance(11)
    claim(client)
    r = status(client, "TK-0001", "DONE", lease_id=old["lease_id"], artifacts=["C:/out/x"])
    assert r.status_code == 409
    assert client.get("/tasks/TK-0001").json()["artifacts"] == []


@pytest.mark.parametrize(
    "arts",
    [
        ["relative/path.txt"],
        ["out.md"],
        ["C:/a", "C:/a"],  # duplicate
        ["/x" * 513],  # 1026 bytes > 1024
        [f"/out/{i}" for i in range(config.ARTIFACTS_MAX_ITEMS + 1)],
    ],
    ids=["relative", "bare-name", "duplicate", "too-long", "too-many"],
)
def test_invalid_artifacts_rejected(client, arts):
    make(client)
    r = client.patch("/tasks/TK-0001", json={"artifacts": arts})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_artifacts_limits_accept_boundary(client):
    make(client)
    arts = [f"/out/{i}" for i in range(config.ARTIFACTS_MAX_ITEMS - 1)] + ["/" + "a" * 1023]
    r = client.patch("/tasks/TK-0001", json={"artifacts": arts})
    assert r.status_code == 200, r.text


def test_artifacts_null_rejected_in_patch(client):
    make(client)
    r = client.patch("/tasks/TK-0001", json={"artifacts": None})
    assert r.status_code == 422
