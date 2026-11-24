"""priority field and creating a task as a dependency of existing tasks."""

import sqlite3

from fastapi.testclient import TestClient

from app.main import create_app


def make(client, **fields):
    r = client.post("/tasks", json={"goal": "do something", "assignee": "w", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


def get(client, task_id):
    return client.get(f"/tasks/{task_id}").json()


def finish(client, task_id, worker="w"):
    assert status(client, task_id, "IN_PROGRESS", assignee=worker).status_code == 200
    assert status(client, task_id, "DONE").status_code == 200


def claim(client, worker):
    return client.post("/tasks/claim-next", json={"assignee": worker})


# ---------- dependents on create ----------

def test_new_task_becomes_dependency_of_todo_task(client):
    make(client)  # TK-0001 TODO
    t = make(client, goal="fix blocker", dependents=["TK-0001"])
    assert t["dependents"] == ["TK-0001"]
    assert t["status"] == "TODO"

    t1 = get(client, "TK-0001")
    assert t1["depends"] == ["TK-0002"]
    assert t1["status"] == "WAITING"

    events = client.get("/tasks/TK-0001/history").json()
    assert [e["type"] for e in events] == ["created", "updated", "waiting"]
    assert events[1]["changes"] == {"depends": [[], ["TK-0002"]]}
    assert events[1]["meta"] == {"trigger": "TK-0002"}
    created = client.get("/tasks/TK-0002/history").json()[0]
    assert created["changes"]["dependents"] == [None, ["TK-0001"]]


def test_blocker_task_pauses_in_progress_task_and_resolving_resumes(client):
    make(client, assignee="w1")
    status(client, "TK-0001", "IN_PROGRESS")
    make(client, goal="fix blocker", priority="HIGH", dependents=["TK-0001"])

    t1 = get(client, "TK-0001")
    assert (t1["status"], t1["assignee"]) == ("PAUSED", "w1")

    finish(client, "TK-0002", worker="w2")
    t1 = get(client, "TK-0001")
    assert (t1["status"], t1["assignee"]) == ("TODO", "w1")


def test_dependents_appends_to_existing_depends(client):
    make(client)                                   # TK-0001
    make(client, depends=["TK-0001"])              # TK-0002 WAITING
    make(client, dependents=["TK-0002"])           # TK-0003
    assert get(client, "TK-0002")["depends"] == ["TK-0001", "TK-0003"]
    finish(client, "TK-0001")
    assert get(client, "TK-0002")["status"] == "WAITING"  # still waits for TK-0003
    finish(client, "TK-0003")
    assert get(client, "TK-0002")["status"] == "TODO"


def test_task_between_depends_and_dependents(client):
    make(client)                                               # TK-0001
    make(client)                                               # TK-0002
    t = make(client, depends=["TK-0001"], dependents=["TK-0002"])  # 1 <- 3 <- 2
    assert t["status"] == "WAITING"
    assert get(client, "TK-0002")["status"] == "WAITING"
    finish(client, "TK-0001")
    assert get(client, "TK-0003")["status"] == "TODO"
    assert get(client, "TK-0002")["status"] == "WAITING"


def test_dependents_unknown_rejected(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "dependents": ["TK-0042"]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "UNKNOWN_DEPENDENT"


def test_dependents_done_rejected(client):
    make(client)
    finish(client, "TK-0001")
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "dependents": ["TK-0001"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENT_DONE"


def test_dependents_cycle_rejected_and_nothing_written(client):
    make(client)                       # TK-0001
    make(client, depends=["TK-0001"])  # TK-0002 -> 1
    # New task depends on 2 (which depends on 1) and wants 1 to depend on it.
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "depends": ["TK-0002"], "dependents": ["TK-0001"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENCY_CYCLE"
    # Same id on both sides is the shortest cycle.
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "depends": ["TK-0001"], "dependents": ["TK-0001"]})
    assert r.status_code == 409
    # Rolled back: no task, no id consumed, TK-0001 untouched.
    assert get(client, "TK-0001")["depends"] == []
    assert make(client)["id"] == "TK-0003"


def test_dependents_still_read_only_on_patch(client):
    make(client)
    make(client)
    r = client.patch("/tasks/TK-0001", json={"dependents": ["TK-0002"]})
    assert r.status_code == 422


# ---------- priority ----------

def test_priority_defaults_to_medium(client):
    assert make(client)["priority"] == "MEDIUM"


def test_priority_validation(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "priority": "URGENT"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "priority"
    make(client)
    assert client.patch("/tasks/TK-0001", json={"priority": None}).status_code == 422


def test_priority_patch_and_history(client):
    make(client)
    r = client.patch("/tasks/TK-0001", json={"priority": "CRITICAL"})
    assert r.json()["priority"] == "CRITICAL"
    ev = client.get("/tasks/TK-0001/history").json()[-1]
    assert ev["changes"] == {"priority": ["MEDIUM", "CRITICAL"]}


def test_priority_filter(client):
    make(client, priority="LOW")
    make(client, priority="HIGH")
    assert [t["id"] for t in client.get("/tasks?priority=HIGH").json()] == ["TK-0002"]


def test_board_sorted_by_priority_then_id(client):
    make(client, priority="LOW")       # 1
    make(client, priority="CRITICAL")  # 2
    make(client)                       # 3 MEDIUM
    make(client, priority="CRITICAL")  # 4
    make(client, priority="HIGH")      # 5
    ids = [t["id"] for t in client.get("/board").json()["TODO"]]
    assert ids == ["TK-0002", "TK-0004", "TK-0005", "TK-0003", "TK-0001"]


def test_claim_next_uses_priority(client):
    make(client, priority="LOW")
    make(client)
    make(client, priority="CRITICAL")
    make(client, priority="HIGH")
    order = [claim(client, "w").json()["id"] for _ in range(4)]
    assert order == ["TK-0003", "TK-0004", "TK-0002", "TK-0001"]


# ---------- effective priority (inheritance from waiting tasks) ----------

def eff(client, task_id):
    t = get(client, task_id)
    return t["effective_priority"], t["effective_priority_from"]


def test_effective_priority_defaults_to_own(client):
    make(client, priority="HIGH")
    assert eff(client, "TK-0001") == ("HIGH", None)


def test_blocker_inherits_priority_of_waiting_task(client):
    make(client, priority="LOW")                                   # TK-0001 blocker
    make(client, priority="CRITICAL", depends=["TK-0001"])         # TK-0002 waits
    assert get(client, "TK-0001")["priority"] == "LOW"             # stored value untouched
    assert eff(client, "TK-0001") == ("CRITICAL", "TK-0002")
    assert eff(client, "TK-0002") == ("CRITICAL", None)


def test_inheritance_is_transitive(client):
    make(client, priority="LOW")                                   # C
    make(client, priority="LOW", depends=["TK-0001"])              # B -> C
    make(client, priority="CRITICAL", depends=["TK-0002"])         # A -> B
    assert eff(client, "TK-0001") == ("CRITICAL", "TK-0003")
    assert eff(client, "TK-0002") == ("CRITICAL", "TK-0003")


def test_inheritance_takes_max_of_several_waiters(client):
    make(client, priority="LOW")
    make(client, priority="MEDIUM", depends=["TK-0001"])
    make(client, priority="HIGH", depends=["TK-0001"])
    assert eff(client, "TK-0001") == ("HIGH", "TK-0003")


def test_own_higher_priority_is_not_lowered(client):
    make(client, priority="CRITICAL")
    make(client, priority="LOW", depends=["TK-0001"])
    assert eff(client, "TK-0001") == ("CRITICAL", None)


def test_inheritance_ends_when_waiter_done_or_dependency_removed(client):
    make(client, priority="LOW")
    make(client, priority="CRITICAL", depends=["TK-0001"])
    client.patch("/tasks/TK-0002", json={"depends": []})
    assert eff(client, "TK-0001") == ("LOW", None)


def test_done_task_does_not_inherit(client):
    make(client, priority="LOW")
    make(client, priority="CRITICAL", depends=["TK-0001"])
    status(client, "TK-0001", "IN_PROGRESS")
    status(client, "TK-0001", "DONE")
    assert eff(client, "TK-0001") == ("LOW", None)


def test_inheritance_follows_priority_changes(client):
    make(client, priority="LOW")
    make(client, priority="LOW", depends=["TK-0001"])
    assert eff(client, "TK-0001") == ("LOW", None)
    client.patch("/tasks/TK-0002", json={"priority": "CRITICAL"})
    assert eff(client, "TK-0001") == ("CRITICAL", "TK-0002")


def test_claim_next_uses_effective_priority(client):
    # The priority-inversion example: the CRITICAL task is waiting on a LOW blocker.
    make(client, priority="LOW")                                   # TK-0001 blocker
    make(client, priority="CRITICAL", depends=["TK-0001"])         # TK-0002 waiting
    make(client, priority="MEDIUM")                                # TK-0003
    make(client, priority="HIGH")                                  # TK-0004
    assert claim(client, "w").json()["id"] == "TK-0001"
    status(client, "TK-0001", "DONE")
    assert claim(client, "w").json()["id"] == "TK-0002"
    assert claim(client, "w").json()["id"] == "TK-0004"


def test_inherited_from_other_workers_task(client):
    # A coder's blocker is boosted by a reviewer's CRITICAL task waiting on it.
    make(client, assignee="coder", priority="LOW")
    make(client, assignee="coder", priority="HIGH")
    make(client, assignee="reviewer", priority="CRITICAL", depends=["TK-0001"])
    assert claim(client, "coder").json()["id"] == "TK-0001"


def test_board_uses_effective_priority(client):
    make(client, priority="LOW")
    make(client, priority="HIGH")
    make(client, priority="CRITICAL", depends=["TK-0001"])
    ids = [t["id"] for t in client.get("/board").json()["TODO"]]
    assert ids == ["TK-0001", "TK-0002"]


def test_long_chain_does_not_overflow(tmp_path):
    # Deeper than Python's default recursion limit; built directly in SQLite for speed.
    n = 3000
    db = tmp_path / "chain.db"
    with TestClient(create_app(db)):
        pass
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO tasks (id, num, status, priority, assignee, goal, context, input_files, "
            "constraints, acceptance_criteria, version, created_at, updated_at) "
            "VALUES (?, ?, 'WAITING', 'LOW', 'w', 'chain', '', '[]', '[]', '[]', 1, '', '')",
            [(f"TK-{i:04d}", i) for i in range(1, n + 1)],
        )
        conn.executemany(
            "INSERT INTO task_depends (task_id, depends_on, position) VALUES (?, ?, 0)",
            [(f"TK-{i:04d}", f"TK-{i - 1:04d}") for i in range(2, n + 1)],
        )
        conn.execute(f"UPDATE tasks SET priority = 'CRITICAL' WHERE id = 'TK-{n:04d}'")
        conn.execute("UPDATE counters SET value = ?", (n,))
    with TestClient(create_app(db)) as c:
        assert eff(c, "TK-0001") == ("CRITICAL", f"TK-{n:04d}")
        assert get(c, "TK-0001")["status"] == "TODO"  # startup reconcile


def test_priority_column_added_to_old_db(tmp_path):
    db = tmp_path / "old.db"
    with TestClient(create_app(db)) as c:
        make(c)
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE tasks DROP COLUMN priority")
    with TestClient(create_app(db)) as c:
        assert get(c, "TK-0001")["priority"] == "MEDIUM"
        assert make(c, priority="LOW")["priority"] == "LOW"
