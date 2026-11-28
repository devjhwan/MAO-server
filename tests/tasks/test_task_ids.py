"""Task ID resolution: case-insensitive IDs and old IDs through `task_aliases` (design 5.7)."""

import sqlite3

import pytest

from helpers import claim, error, get, history, make, status


@pytest.fixture
def alias(tmp_path):
    """Insert `old_id -> new_id` rows directly (the migration that writes them comes later)."""
    def add(old_id, new_id):
        with sqlite3.connect(tmp_path / "test.db") as conn:
            conn.execute("INSERT INTO task_aliases (old_id, new_id) VALUES (?, ?)", (old_id, new_id))
    return add


def stored_ids(tmp_path):
    with sqlite3.connect(tmp_path / "test.db") as conn:
        return {
            "tasks": [r[0] for r in conn.execute("SELECT id FROM tasks")],
            "depends": [r for r in conn.execute("SELECT task_id, depends_on FROM task_depends")],
            "events": {r[0] for r in conn.execute("SELECT task_id FROM task_events")},
        }


# ---------- former_ids ----------

def test_former_ids_empty_for_normal_tasks(client):
    t = make(client)
    assert t["former_ids"] == []
    assert get(client, t["id"])["former_ids"] == []
    assert client.get("/tasks").json()[0]["former_ids"] == []
    assert client.get("/board").json()["TODO"][0]["former_ids"] == []


def test_former_ids_lists_aliases_in_order(client, alias):
    make(client)
    alias("TK-0009", "INBOX-1")
    alias("TK-0002", "INBOX-1")
    assert get(client, "INBOX-1")["former_ids"] == ["TK-0002", "TK-0009"]


# ---------- lowercase IDs on every route ----------

def test_lowercase_get_patch_history(client):
    make(client)
    r = client.get("/tasks/inbox-1")
    assert r.status_code == 200 and r.json()["id"] == "INBOX-1"
    r = client.patch("/tasks/inbox-1", json={"goal": "changed"})
    assert r.status_code == 200 and r.json()["id"] == "INBOX-1" and r.json()["goal"] == "changed"
    h = client.get("/tasks/Inbox-1/history").json()
    assert [e["type"] for e in h] == ["created", "updated"] and {e["task_id"] for e in h} == {"INBOX-1"}


def test_lowercase_status_and_heartbeat(client):
    make(client)
    r = status(client, "inbox-1", "IN_PROGRESS")
    assert r.status_code == 200 and r.json()["id"] == "INBOX-1"
    r = client.post("/tasks/inbox-1/heartbeat", json={"lease_id": r.json()["lease_id"]})
    assert r.status_code == 200 and r.json()["task_id"] == "INBOX-1"


def test_lowercase_delete(client, tmp_path):
    make(client)
    assert client.delete("/tasks/inbox-1").status_code == 204
    assert client.get("/tasks/INBOX-1").status_code == 404
    assert [e["type"] for e in history(client, "inbox-1")] == ["created", "deleted"]
    assert stored_ids(tmp_path)["events"] == {"INBOX-1"}


def test_lowercase_events_filter(client):
    make(client)
    make(client)
    evs = client.get("/events", params={"task_id": "inbox-2"}).json()
    assert [e["task_id"] for e in evs] == ["INBOX-2"]


def test_lowercase_depends_and_dependents(client, tmp_path):
    make(client)
    b = make(client, depends=["inbox-1"])
    assert b["depends"] == ["INBOX-1"] and b["status"] == "WAITING"
    c = make(client, dependents=["inbox-2"])  # project inherited from the dependent
    assert c["id"] == "INBOX-3"
    assert get(client, "INBOX-2")["depends"] == ["INBOX-1", "INBOX-3"]
    created = client.get("/tasks/INBOX-3/history").json()[0]
    assert created["changes"]["dependents"] == [None, ["INBOX-2"]]
    r = client.patch("/tasks/INBOX-3", json={"depends": ["inbox-1"]})
    assert r.status_code == 200 and r.json()["depends"] == ["INBOX-1"]
    deps = stored_ids(tmp_path)["depends"]
    assert all(t == t.upper() and d == d.upper() for t, d in deps)


def test_lowercase_self_dependency_rejected(client):
    make(client)
    r = client.patch("/tasks/inbox-1", json={"depends": ["inbox-1"]})
    assert error(r) == (422, "INVALID_DEPENDS")


def test_unknown_lowercase_id_404_with_canonical_message(client):
    r = client.get("/tasks/inbox-9")
    assert error(r) == (404, "TASK_NOT_FOUND")
    assert "INBOX-9" in r.json()["error"]["message"]
    r = client.post("/tasks", json={"goal": "g", "assignee": "w", "project_id": "inbox", "depends": ["inbox-9"]})
    assert error(r) == (422, "UNKNOWN_DEPENDENCY") and r.json()["error"]["missing"] == ["INBOX-9"]


# ---------- old IDs through task_aliases ----------

def test_alias_get_patch_history_events(client, alias):
    make(client)
    alias("TK-0008", "INBOX-1")
    for old in ("TK-0008", "tk-0008"):
        r = client.get(f"/tasks/{old}")
        assert r.status_code == 200 and r.json()["id"] == "INBOX-1" and r.json()["former_ids"] == ["TK-0008"]
    r = client.patch("/tasks/TK-0008", json={"goal": "via alias"})
    assert r.status_code == 200 and r.json()["id"] == "INBOX-1" and r.json()["goal"] == "via alias"
    h = client.get("/tasks/tk-0008/history").json()
    assert [e["type"] for e in h] == ["created", "updated"] and {e["task_id"] for e in h} == {"INBOX-1"}
    evs = client.get("/events", params={"task_id": "TK-0008"}).json()
    assert [e["task_id"] for e in evs] == ["INBOX-1", "INBOX-1"]


def test_alias_status_and_heartbeat(client, alias):
    make(client)
    alias("TK-0008", "INBOX-1")
    r = status(client, "TK-0008", "IN_PROGRESS")
    assert r.status_code == 200 and r.json()["id"] == "INBOX-1"
    r = client.post("/tasks/tk-0008/heartbeat", json={"lease_id": r.json()["lease_id"]})
    assert r.status_code == 200 and r.json()["task_id"] == "INBOX-1"


def test_alias_heartbeat_on_claimed_task(client, alias):
    make(client)
    alias("TK-0001", "INBOX-1")
    lease = claim(client, "w").json()["lease_id"]
    r = client.post("/tasks/TK-0001/heartbeat", json={"lease_id": lease})
    assert r.status_code == 200 and r.json()["task_id"] == "INBOX-1"


def test_alias_delete(client, alias):
    make(client)
    alias("TK-0008", "INBOX-1")
    assert client.delete("/tasks/TK-0008").status_code == 204
    assert client.get("/tasks/INBOX-1").status_code == 404
    # The alias outlives the task, so history through the old ID still works.
    assert [e["type"] for e in history(client, "TK-0008")] == ["created", "deleted"]


def test_alias_in_depends_and_dependents_stores_new_id(client, alias, tmp_path):
    make(client)
    alias("TK-0008", "INBOX-1")
    b = make(client, depends=["TK-0008"])
    assert b["depends"] == ["INBOX-1"]
    assert get(client, "INBOX-1")["dependents"] == ["INBOX-2"]
    c = make(client, dependents=["tk-0008"])
    assert get(client, "INBOX-1")["depends"] == [c["id"]]
    alias("TK-0003", c["id"])
    r = client.patch("/tasks/INBOX-2", json={"depends": ["TK-0003"]})
    assert r.status_code == 200 and r.json()["depends"] == [c["id"]]
    ids = stored_ids(tmp_path)
    assert {d for row in ids["depends"] for d in row} <= set(ids["tasks"])
    assert "TK-0008" not in ids["events"] and "TK-0003" not in ids["events"]


def test_alias_self_dependency_rejected(client, alias):
    make(client)
    alias("TK-0008", "INBOX-1")
    r = client.patch("/tasks/INBOX-1", json={"depends": ["TK-0008"]})
    assert error(r) == (422, "INVALID_DEPENDS")


def test_existing_task_wins_over_alias(client, alias):
    make(client)
    make(client)
    alias("INBOX-1", "INBOX-2")  # never written in practice; a live task ID is not shadowed
    assert get(client, "INBOX-1")["id"] == "INBOX-1"


# ---------- duplicates after resolution ----------

@pytest.mark.parametrize("ids", [["TK-0008", "INBOX-1"], ["inbox-1", "INBOX-1"], ["tk-0008", "TK-0008"]])
def test_old_and_new_id_in_depends_rejected(client, alias, ids):
    make(client)
    alias("TK-0008", "INBOX-1")
    r = client.post("/tasks", json={"goal": "g", "assignee": "w", "project_id": "inbox", "depends": ids})
    assert error(r) == (422, "INVALID_DEPENDS")
    assert r.json()["error"]["field"] == "depends"
    assert r.json()["error"]["message"] == "duplicate task after id resolution: INBOX-1"
    make(client)
    r = client.patch("/tasks/INBOX-2", json={"depends": ids})
    assert error(r) == (422, "INVALID_DEPENDS") and r.json()["error"]["field"] == "depends"


def test_old_and_new_id_in_dependents_rejected(client, alias):
    make(client)
    alias("TK-0008", "INBOX-1")
    r = client.post("/tasks", json={"goal": "g", "assignee": "w", "dependents": ["TK-0008", "INBOX-1"]})
    assert error(r) == (422, "INVALID_DEPENDS")
    assert r.json()["error"]["field"] == "dependents"
    assert len(client.get("/tasks").json()) == 1
