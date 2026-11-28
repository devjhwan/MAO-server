"""WAITING/PAUSED states, claim-next, dependents, and change history."""

import sqlite3

from fastapi.testclient import TestClient

from board.main import create_app


def make(client, **fields):
    r = client.post("/tasks", json={"goal": "do something", "assignee": "w", "project_id": "inbox", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


def claim(client, worker):
    return client.post("/tasks/claim-next", json={"assignee": worker})


def get(client, task_id):
    return client.get(f"/tasks/{task_id}").json()


def finish(client, task_id, worker="w"):
    assert status(client, task_id, "IN_PROGRESS", assignee=worker).status_code == 200
    assert status(client, task_id, "DONE").status_code == 200


def event_types(client, task_id):
    return [e["type"] for e in client.get(f"/tasks/{task_id}/history").json()]


# ---------- WAITING (not started) ----------

def test_created_waiting_then_ready_when_dependency_done(client):
    make(client)
    assert make(client, depends=["INBOX-1"])["status"] == "WAITING"
    finish(client, "INBOX-1")
    assert get(client, "INBOX-2")["status"] == "TODO"
    assert event_types(client, "INBOX-2") == ["created", "ready"]


def test_waiting_until_all_dependencies_done(client):
    make(client)
    make(client)
    make(client, depends=["INBOX-1", "INBOX-2"])
    finish(client, "INBOX-1")
    assert get(client, "INBOX-3")["status"] == "WAITING"
    finish(client, "INBOX-2")
    assert get(client, "INBOX-3")["status"] == "TODO"


def test_adding_dependency_to_todo_task_makes_it_waiting(client):
    make(client)
    make(client)
    r = client.patch("/tasks/INBOX-2", json={"depends": ["INBOX-1"]})
    assert r.json()["status"] == "WAITING"
    assert event_types(client, "INBOX-2") == ["created", "updated", "waiting"]


def test_reopened_dependency_makes_todo_dependent_waiting(client):
    make(client)
    make(client, depends=["INBOX-1"])
    finish(client, "INBOX-1")
    assert get(client, "INBOX-2")["status"] == "TODO"
    status(client, "INBOX-1", "TODO")
    assert get(client, "INBOX-2")["status"] == "WAITING"


def test_reopen_with_unfinished_dependency_goes_to_waiting(client):
    make(client)
    make(client, depends=["INBOX-1"])
    finish(client, "INBOX-1")
    finish(client, "INBOX-2")
    status(client, "INBOX-1", "TODO")
    r = status(client, "INBOX-2", "TODO")
    assert r.status_code == 200
    assert r.json()["status"] == "WAITING"


def test_waiting_task_assignee_can_change_but_not_clear(client):
    make(client)
    t = make(client, assignee="w1", depends=["INBOX-1"])
    assert (t["status"], t["assignee"]) == ("WAITING", "w1")
    assert client.patch("/tasks/INBOX-2", json={"assignee": "w2"}).json()["assignee"] == "w2"
    assert client.patch("/tasks/INBOX-2", json={"assignee": None}).status_code == 422


# ---------- PAUSED (started, then waiting) ----------

def test_reopened_dependency_pauses_in_progress_dependent(client):
    make(client)
    make(client, depends=["INBOX-1"])
    finish(client, "INBOX-1")
    status(client, "INBOX-2", "IN_PROGRESS", assignee="w2")

    status(client, "INBOX-1", "TODO")  # reopen
    t2 = get(client, "INBOX-2")
    assert t2["status"] == "PAUSED"
    assert t2["assignee"] == "w2"  # kept so the same worker resumes

    ev = client.get("/tasks/INBOX-2/history").json()[-1]
    assert ev["type"] == "paused"
    assert ev["changes"] == {"status": ["IN_PROGRESS", "PAUSED"]}
    assert ev["meta"] == {"trigger": "INBOX-1", "pending": ["INBOX-1"]}

    # Worker trying to complete a paused task is told why.
    r = status(client, "INBOX-2", "DONE")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENCIES_NOT_DONE"
    assert r.json()["error"]["pending"] == ["INBOX-1"]

    finish(client, "INBOX-1")
    t2 = get(client, "INBOX-2")
    assert (t2["status"], t2["assignee"]) == ("TODO", "w2")
    assert event_types(client, "INBOX-2")[-1] == "ready"
    assert claim(client, "w2").json()["id"] == "INBOX-2"


def test_adding_unfinished_dependency_pauses_and_removing_resumes(client):
    make(client)
    make(client, assignee="w1")
    status(client, "INBOX-2", "IN_PROGRESS")

    r = client.patch("/tasks/INBOX-2", json={"depends": ["INBOX-1"]})
    assert r.json()["status"] == "PAUSED"
    r = client.patch("/tasks/INBOX-2", json={"depends": []})
    assert (r.json()["status"], r.json()["assignee"]) == ("TODO", "w1")
    assert event_types(client, "INBOX-2") == [
        "created", "status_changed", "updated", "paused", "updated", "ready",
    ]


def test_paused_task_requires_assignee(client):
    make(client)
    make(client, assignee="w1")
    status(client, "INBOX-2", "IN_PROGRESS")
    client.patch("/tasks/INBOX-2", json={"depends": ["INBOX-1"]})
    r = client.patch("/tasks/INBOX-2", json={"assignee": None})
    assert r.status_code == 422
    # Reassigning to another worker is fine.
    assert client.patch("/tasks/INBOX-2", json={"assignee": "w2"}).status_code == 200


def test_release_paused_task_goes_to_waiting_and_keeps_assignee(client):
    make(client)
    make(client, assignee="w1")
    status(client, "INBOX-2", "IN_PROGRESS")
    client.patch("/tasks/INBOX-2", json={"depends": ["INBOX-1"]})

    r = status(client, "INBOX-2", "TODO")
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["assignee"]) == ("WAITING", "w1")
    finish(client, "INBOX-1")
    assert claim(client, "w1").json()["id"] == "INBOX-2"


def test_reopened_dependency_does_not_touch_done_dependent(client):
    make(client)
    make(client, depends=["INBOX-1"])
    finish(client, "INBOX-1")
    finish(client, "INBOX-2")
    status(client, "INBOX-1", "TODO")
    assert get(client, "INBOX-2")["status"] == "DONE"


# ---------- manual transitions ----------

def test_waiting_and_paused_cannot_be_set_manually(client):
    make(client)
    for target in ("WAITING", "PAUSED"):
        r = status(client, "INBOX-1", target)
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "INVALID_TRANSITION"


def test_waiting_cannot_be_left_manually(client):
    make(client)
    make(client, depends=["INBOX-1"])
    for target in ("TODO", "IN_PROGRESS", "DONE"):
        r = status(client, "INBOX-2", target, assignee="w")
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "DEPENDENCIES_NOT_DONE"


def test_board_columns(client):
    make(client)                                    # INBOX-1 TODO
    make(client, depends=["INBOX-1"])               # INBOX-2 WAITING
    make(client, assignee="w")                      # INBOX-3
    status(client, "INBOX-3", "IN_PROGRESS")
    client.patch("/tasks/INBOX-3", json={"depends": ["INBOX-1"]})  # PAUSED
    b = client.get("/board").json()
    assert list(b) == ["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]
    assert [t["id"] for t in b["TODO"]] == ["INBOX-1"]
    assert [t["id"] for t in b["WAITING"]] == ["INBOX-2"]
    assert [t["id"] for t in b["PAUSED"]] == ["INBOX-3"]


# ---------- startup reconcile / migration ----------

def test_startup_reconcile_fixes_invariant(tmp_path):
    db = tmp_path / "r.db"
    with TestClient(create_app(db)) as c:
        make(c)
        make(c, depends=["INBOX-1"])
    # Simulate inconsistent data: dependent TODO with unfinished dependency.
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET status = 'TODO' WHERE id = 'INBOX-2'")
    with TestClient(create_app(db)) as c:
        assert get(c, "INBOX-2")["status"] == "WAITING"


# ---------- dependents (reverse direction) ----------

def test_dependents_is_computed(client):
    make(client)
    make(client, depends=["INBOX-1"])
    make(client, depends=["INBOX-1"])
    assert get(client, "INBOX-1")["dependents"] == ["INBOX-2", "INBOX-3"]
    client.patch("/tasks/INBOX-2", json={"depends": []})
    assert get(client, "INBOX-1")["dependents"] == ["INBOX-3"]


def test_dependents_is_read_only(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"dependents": ["INBOX-1"]})
    assert r.status_code == 422


# ---------- claim-next ----------

def test_claim_next_picks_oldest_own_task(client):
    make(client, assignee="w1")                        # INBOX-1 claimable
    make(client, assignee="w1", depends=["INBOX-1"])   # INBOX-2 waiting
    make(client, assignee="other")                     # INBOX-3 someone else's
    make(client, assignee="w1")                        # INBOX-4 claimable

    r = claim(client, "w1")
    assert r.status_code == 200
    t = r.json()
    assert (t["id"], t["status"], t["assignee"], t["version"]) == ("INBOX-1", "IN_PROGRESS", "w1", 2)
    assert claim(client, "w1").json()["id"] == "INBOX-4"
    assert claim(client, "w1").status_code == 204


def test_claim_next_never_returns_other_workers_tasks(client):
    make(client, assignee="coder", priority="CRITICAL")
    make(client, assignee="reviewer")
    assert claim(client, "reviewer").json()["id"] == "INBOX-2"
    assert claim(client, "reviewer").status_code == 204
    assert get(client, "INBOX-1")["status"] == "TODO"


def test_claim_next_empty_returns_204(client):
    r = claim(client, "w1")
    assert r.status_code == 204
    assert r.content == b""


def test_claim_next_records_event(client):
    make(client, assignee="w1")
    client.post("/tasks/claim-next", json={"assignee": "w1"}, headers={"X-Actor": "w1-instance-3"})
    ev = client.get("/tasks/INBOX-1/history").json()[-1]
    assert ev["type"] == "claimed"
    assert ev["actor"] == "w1-instance-3"  # instance id via X-Actor; defaults to assignee
    assert ev["changes"] == {"status": ["TODO", "IN_PROGRESS"]}


def test_claim_next_validates_body(client):
    assert client.post("/tasks/claim-next", json={}).status_code == 422
    assert client.post("/tasks/claim-next", json={"assignee": "w", "x": 1}).status_code == 422


# ---------- history ----------

def test_history_lifecycle(client):
    h = {"X-Actor": "orchestrator"}
    client.post("/tasks", json={"goal": "g", "assignee": "w", "project_id": "inbox"}, headers=h)
    client.patch("/tasks/INBOX-1", json={"goal": "g2"}, headers=h)
    status(client, "INBOX-1", "IN_PROGRESS", assignee="w1")
    events = client.get("/tasks/INBOX-1/history").json()

    assert [e["type"] for e in events] == ["created", "updated", "status_changed"]
    assert [e["version"] for e in events] == [1, 2, 3]
    assert events[0]["actor"] == "orchestrator"
    assert events[0]["changes"]["goal"] == [None, "g"]
    assert events[1]["changes"] == {"goal": ["g", "g2"]}
    assert events[2]["actor"] is None


def test_noop_patch_records_nothing(client):
    make(client, goal="same")
    r = client.patch("/tasks/INBOX-1", json={"goal": "same"})
    assert r.json()["version"] == 1
    assert event_types(client, "INBOX-1") == ["created"]


def test_history_survives_delete(client):
    make(client)
    client.delete("/tasks/INBOX-1", headers={"X-Actor": "admin"})
    events = client.get("/tasks/INBOX-1/history").json()
    assert [e["type"] for e in events] == ["created", "deleted"]
    assert events[-1]["actor"] == "admin"
    assert events[-1]["changes"]["goal"] == ["do something", None]


def test_history_unknown_task_404(client):
    assert client.get("/tasks/INBOX-9999/history").status_code == 404


def test_events_feed_paging(client):
    make(client)
    make(client)
    claim(client, "w")
    all_events = client.get("/events").json()
    assert [(e["task_id"], e["type"]) for e in all_events] == [
        ("INBOX-1", "created"), ("INBOX-2", "created"), ("INBOX-1", "claimed"),
    ]
    after = all_events[0]["id"]
    page = client.get(f"/events?after={after}&limit=1").json()
    assert [e["id"] for e in page] == [all_events[1]["id"]]
    assert [e["type"] for e in client.get("/events?task_id=INBOX-2").json()] == ["created"]
