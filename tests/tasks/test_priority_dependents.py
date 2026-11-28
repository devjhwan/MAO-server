"""priority field and creating a task as a dependency of existing tasks."""

import sqlite3

from fastapi.testclient import TestClient

from board.main import create_app
from helpers import claim, get, make, status


def finish(client, task_id, worker="w"):
    assert status(client, task_id, "IN_PROGRESS", assignee=worker).status_code == 200
    assert status(client, task_id, "DONE").status_code == 200


# ---------- dependents on create ----------

def test_new_task_becomes_dependency_of_todo_task(client):
    make(client)  # INBOX-1 TODO
    t = make(client, goal="fix blocker", dependents=["INBOX-1"])
    assert t["dependents"] == ["INBOX-1"]
    assert t["status"] == "TODO"

    t1 = get(client, "INBOX-1")
    assert t1["depends"] == ["INBOX-2"]
    assert t1["status"] == "WAITING"

    events = client.get("/tasks/INBOX-1/history").json()
    assert [e["type"] for e in events] == ["created", "updated", "waiting"]
    assert events[1]["changes"] == {"depends": [[], ["INBOX-2"]]}
    assert events[1]["meta"] == {"trigger": "INBOX-2"}
    created = client.get("/tasks/INBOX-2/history").json()[0]
    assert created["changes"]["dependents"] == [None, ["INBOX-1"]]


def test_blocker_task_pauses_in_progress_task_and_resolving_resumes(client):
    make(client, assignee="w1")
    status(client, "INBOX-1", "IN_PROGRESS")
    make(client, goal="fix blocker", priority="HIGH", dependents=["INBOX-1"])

    t1 = get(client, "INBOX-1")
    assert (t1["status"], t1["assignee"]) == ("PAUSED", "w1")

    finish(client, "INBOX-2", worker="w2")
    t1 = get(client, "INBOX-1")
    assert (t1["status"], t1["assignee"]) == ("TODO", "w1")


def test_dependents_appends_to_existing_depends(client):
    make(client)                                   # INBOX-1
    make(client, depends=["INBOX-1"])              # INBOX-2 WAITING
    make(client, dependents=["INBOX-2"])           # INBOX-3
    assert get(client, "INBOX-2")["depends"] == ["INBOX-1", "INBOX-3"]
    finish(client, "INBOX-1")
    assert get(client, "INBOX-2")["status"] == "WAITING"  # still waits for INBOX-3
    finish(client, "INBOX-3")
    assert get(client, "INBOX-2")["status"] == "TODO"


def test_task_between_depends_and_dependents(client):
    make(client)                                               # INBOX-1
    make(client)                                               # INBOX-2
    t = make(client, depends=["INBOX-1"], dependents=["INBOX-2"])  # 1 <- 3 <- 2
    assert t["status"] == "WAITING"
    assert get(client, "INBOX-2")["status"] == "WAITING"
    finish(client, "INBOX-1")
    assert get(client, "INBOX-3")["status"] == "TODO"
    assert get(client, "INBOX-2")["status"] == "WAITING"


def test_dependents_unknown_rejected(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "dependents": ["INBOX-42"]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "UNKNOWN_DEPENDENT"


def test_dependents_done_rejected(client):
    make(client)
    finish(client, "INBOX-1")
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "dependents": ["INBOX-1"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENT_DONE"


def test_dependents_cycle_rejected_and_nothing_written(client):
    make(client)                       # INBOX-1
    make(client, depends=["INBOX-1"])  # INBOX-2 -> 1
    # New task depends on 2 (which depends on 1) and wants 1 to depend on it.
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "depends": ["INBOX-2"], "dependents": ["INBOX-1"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENCY_CYCLE"
    # Same id on both sides is the shortest cycle.
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "depends": ["INBOX-1"], "dependents": ["INBOX-1"]})
    assert r.status_code == 409
    # Rolled back: no task, no id consumed, INBOX-1 untouched.
    assert get(client, "INBOX-1")["depends"] == []
    assert make(client)["id"] == "INBOX-3"


def test_dependents_still_read_only_on_patch(client):
    make(client)
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"dependents": ["INBOX-2"]})
    assert r.status_code == 422


# ---------- priority ----------

def test_priority_defaults_to_medium(client):
    assert make(client)["priority"] == "MEDIUM"


def test_priority_validation(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "priority": "URGENT"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "priority"
    make(client)
    assert client.patch("/tasks/INBOX-1", json={"priority": None}).status_code == 422


def test_priority_patch_and_history(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"priority": "CRITICAL"})
    assert r.json()["priority"] == "CRITICAL"
    ev = client.get("/tasks/INBOX-1/history").json()[-1]
    assert ev["changes"] == {"priority": ["MEDIUM", "CRITICAL"]}


def test_priority_filter(client):
    make(client, priority="LOW")
    make(client, priority="HIGH")
    assert [t["id"] for t in client.get("/tasks?priority=HIGH").json()] == ["INBOX-2"]


def test_board_sorted_by_priority_then_id(client):
    make(client, priority="LOW")       # 1
    make(client, priority="CRITICAL")  # 2
    make(client)                       # 3 MEDIUM
    make(client, priority="CRITICAL")  # 4
    make(client, priority="HIGH")      # 5
    ids = [t["id"] for t in client.get("/board").json()["TODO"]]
    assert ids == ["INBOX-2", "INBOX-4", "INBOX-5", "INBOX-3", "INBOX-1"]


def test_claim_next_uses_priority(client):
    make(client, priority="LOW")
    make(client)
    make(client, priority="CRITICAL")
    make(client, priority="HIGH")
    order = [claim(client, "w").json()["id"] for _ in range(4)]
    assert order == ["INBOX-3", "INBOX-4", "INBOX-2", "INBOX-1"]


# ---------- effective priority (inheritance from waiting tasks) ----------

def eff(client, task_id):
    t = get(client, task_id)
    return t["effective_priority"], t["effective_priority_from"]


def test_effective_priority_defaults_to_own(client):
    make(client, priority="HIGH")
    assert eff(client, "INBOX-1") == ("HIGH", None)


def test_blocker_inherits_priority_of_waiting_task(client):
    make(client, priority="LOW")                                   # INBOX-1 blocker
    make(client, priority="CRITICAL", depends=["INBOX-1"])         # INBOX-2 waits
    assert get(client, "INBOX-1")["priority"] == "LOW"             # stored value untouched
    assert eff(client, "INBOX-1") == ("CRITICAL", "INBOX-2")
    assert eff(client, "INBOX-2") == ("CRITICAL", None)


def test_inheritance_is_transitive(client):
    make(client, priority="LOW")                                   # C
    make(client, priority="LOW", depends=["INBOX-1"])              # B -> C
    make(client, priority="CRITICAL", depends=["INBOX-2"])         # A -> B
    assert eff(client, "INBOX-1") == ("CRITICAL", "INBOX-3")
    assert eff(client, "INBOX-2") == ("CRITICAL", "INBOX-3")


def test_inheritance_takes_max_of_several_waiters(client):
    make(client, priority="LOW")
    make(client, priority="MEDIUM", depends=["INBOX-1"])
    make(client, priority="HIGH", depends=["INBOX-1"])
    assert eff(client, "INBOX-1") == ("HIGH", "INBOX-3")


def test_own_higher_priority_is_not_lowered(client):
    make(client, priority="CRITICAL")
    make(client, priority="LOW", depends=["INBOX-1"])
    assert eff(client, "INBOX-1") == ("CRITICAL", None)


def test_inheritance_ends_when_waiter_done_or_dependency_removed(client):
    make(client, priority="LOW")
    make(client, priority="CRITICAL", depends=["INBOX-1"])
    client.patch("/tasks/INBOX-2", json={"depends": []})
    assert eff(client, "INBOX-1") == ("LOW", None)


def test_done_task_does_not_inherit(client):
    make(client, priority="LOW")
    make(client, priority="CRITICAL", depends=["INBOX-1"])
    status(client, "INBOX-1", "IN_PROGRESS")
    status(client, "INBOX-1", "DONE")
    assert eff(client, "INBOX-1") == ("LOW", None)


def test_inheritance_follows_priority_changes(client):
    make(client, priority="LOW")
    make(client, priority="LOW", depends=["INBOX-1"])
    assert eff(client, "INBOX-1") == ("LOW", None)
    client.patch("/tasks/INBOX-2", json={"priority": "CRITICAL"})
    assert eff(client, "INBOX-1") == ("CRITICAL", "INBOX-2")


def test_claim_next_uses_effective_priority(client):
    # The priority-inversion example: the CRITICAL task is waiting on a LOW blocker.
    make(client, priority="LOW")                                   # INBOX-1 blocker
    make(client, priority="CRITICAL", depends=["INBOX-1"])         # INBOX-2 waiting
    make(client, priority="MEDIUM")                                # INBOX-3
    make(client, priority="HIGH")                                  # INBOX-4
    assert claim(client, "w").json()["id"] == "INBOX-1"
    status(client, "INBOX-1", "DONE")
    assert claim(client, "w").json()["id"] == "INBOX-2"
    assert claim(client, "w").json()["id"] == "INBOX-4"


def test_inherited_from_other_workers_task(client):
    # A coder's blocker is boosted by a reviewer's CRITICAL task waiting on it.
    make(client, assignee="coder", priority="LOW")
    make(client, assignee="coder", priority="HIGH")
    make(client, assignee="reviewer", priority="CRITICAL", depends=["INBOX-1"])
    assert claim(client, "coder").json()["id"] == "INBOX-1"


def test_board_uses_effective_priority(client):
    make(client, priority="LOW")
    make(client, priority="HIGH")
    make(client, priority="CRITICAL", depends=["INBOX-1"])
    ids = [t["id"] for t in client.get("/board").json()["TODO"]]
    assert ids == ["INBOX-1", "INBOX-2"]


def test_long_chain_does_not_overflow(tmp_path):
    # Deeper than Python's default recursion limit; built directly in SQLite for speed.
    n = 3000
    db = tmp_path / "chain.db"
    with TestClient(create_app(db)):
        pass
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO tasks (id, num, project_id, status, priority, assignee, goal, context, input_files, "
            "constraints, acceptance_criteria, version, created_at, updated_at) "
            "VALUES (?, ?, 'inbox', 'WAITING', 'LOW', 'w', 'chain', '', '[]', '[]', '[]', 1, '', '')",
            [(f"INBOX-{i}", i) for i in range(1, n + 1)],
        )
        conn.executemany(
            "INSERT INTO task_depends (task_id, depends_on, position) VALUES (?, ?, 0)",
            [(f"INBOX-{i}", f"INBOX-{i - 1}") for i in range(2, n + 1)],
        )
        conn.execute(f"UPDATE tasks SET priority = 'CRITICAL' WHERE id = 'INBOX-{n}'")
        conn.execute("UPDATE counters SET value = ? WHERE name = 'task'", (n,))
        conn.execute("INSERT INTO counters (name, value) VALUES ('key:INBOX', ?)", (n,))
    with TestClient(create_app(db)) as c:
        assert eff(c, "INBOX-1") == ("CRITICAL", f"INBOX-{n}")
        assert get(c, "INBOX-1")["status"] == "TODO"  # startup reconcile
