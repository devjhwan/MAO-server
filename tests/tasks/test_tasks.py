import pytest


def make(client, **fields):
    body = {"goal": "do something", "assignee": "w", "project_id": "inbox", **fields}
    r = client.post("/tasks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


# ---------- CRUD ----------

def test_create_and_get(client):
    t = make(
        client,
        context="some context",
        input_files=["C:/work/src", "/home/me/repo"],
        constraints=["no new deps"],
        acceptance_criteria=["tests pass"],
    )
    assert t["id"] == "INBOX-1"
    assert t["status"] == "TODO"
    assert t["assignee"] == "w"
    assert t["version"] == 1
    assert client.get("/tasks/INBOX-1").json() == t


def test_ids_are_sequential_and_not_reused(client):
    make(client)
    make(client)
    assert client.delete("/tasks/INBOX-2").status_code == 204
    assert make(client)["id"] == "INBOX-3"


def test_get_missing_returns_404(client):
    r = client.get("/tasks/INBOX-9999")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "TASK_NOT_FOUND"


def test_list_filters(client):
    make(client, assignee="w1")
    make(client, assignee="w2")
    status(client, "INBOX-1", "IN_PROGRESS")
    assert [t["id"] for t in client.get("/tasks?status=IN_PROGRESS").json()] == ["INBOX-1"]
    assert [t["id"] for t in client.get("/tasks?assignee=w2").json()] == ["INBOX-2"]


def test_patch_updates_fields_and_bumps_version(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"goal": "new goal", "assignee": "w1"})
    assert r.status_code == 200
    assert r.json()["goal"] == "new goal"
    assert r.json()["assignee"] == "w1"
    assert r.json()["version"] == 2


def test_patch_cannot_change_status(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"status": "DONE"})
    assert r.status_code == 422


def test_board(client):
    make(client, assignee="w1")
    make(client)
    status(client, "INBOX-1", "IN_PROGRESS")
    b = client.get("/board").json()
    assert [t["id"] for t in b["TODO"]] == ["INBOX-2"]
    assert [t["id"] for t in b["IN_PROGRESS"]] == ["INBOX-1"]
    assert b["DONE"] == []


# ---------- validation ----------

def test_unknown_field_rejected(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "owner": 1})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "owner"


@pytest.mark.parametrize(
    "body, field",
    [
        ({"goal": "a" * 151}, "goal"),
        ({"goal": "가" * 51}, "goal"),  # 153 bytes in UTF-8
        ({"goal": "line1\nline2"}, "goal"),
        ({"goal": "   "}, "goal"),
        ({"goal": "x", "context": "a" * 601}, "context"),
        ({"goal": "x", "constraints": ["a" * 200, "b" * 101]}, "constraints"),
        ({"goal": "x", "acceptance_criteria": ["a" * 501]}, "acceptance_criteria"),
        ({"goal": "x", "input_files": ["relative/path"]}, "input_files"),
        ({"goal": "x", "depends": ["BAD"]}, "depends.0"),
    ],
)
def test_field_validation(client, body, field):
    r = client.post("/tasks", json={"assignee": "w", **body})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"][0]["field"] == field


def test_goal_at_byte_limit_ok(client):
    make(client, goal="a" * 150)


def test_patch_rejects_null_for_required_field(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"goal": None})
    assert r.status_code == 422


# ---------- depends ----------

def test_unknown_dependency_rejected(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "project_id": "inbox", "depends": ["INBOX-42"]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "UNKNOWN_DEPENDENCY"


def test_self_dependency_rejected(client):
    make(client)
    r = client.patch("/tasks/INBOX-1", json={"depends": ["INBOX-1"]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "INVALID_DEPENDS"


def test_cycle_rejected(client):
    make(client)                       # INBOX-1
    make(client, depends=["INBOX-1"])  # INBOX-2 -> 1
    make(client, depends=["INBOX-2"])  # INBOX-3 -> 2
    r = client.patch("/tasks/INBOX-1", json={"depends": ["INBOX-3"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENCY_CYCLE"


def test_delete_blocked_by_dependents(client):
    make(client)
    make(client, depends=["INBOX-1"])
    r = client.delete("/tasks/INBOX-1")
    assert r.status_code == 409
    assert r.json()["error"]["dependents"] == ["INBOX-2"]
    assert client.delete("/tasks/INBOX-2").status_code == 204
    assert client.delete("/tasks/INBOX-1").status_code == 204


# ---------- status ----------

def test_full_lifecycle(client):
    make(client)
    r = status(client, "INBOX-1", "IN_PROGRESS", assignee="w1")
    assert r.status_code == 200
    assert r.json()["assignee"] == "w1"
    r = status(client, "INBOX-1", "DONE")
    assert r.json()["status"] == "DONE"
    assert r.json()["assignee"] == "w1"
    r = status(client, "INBOX-1", "TODO")  # reopen keeps assignee
    assert r.json()["status"] == "TODO"
    assert r.json()["assignee"] == "w1"


def test_create_requires_assignee(client):
    r = client.post("/tasks", json={"goal": "x"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "assignee"
    r = client.post("/tasks", json={"goal": "x", "assignee": None})
    assert r.status_code == 422


def test_todo_to_done_is_invalid(client):
    make(client)
    r = status(client, "INBOX-1", "DONE")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "INVALID_TRANSITION"


def test_release_keeps_assignee(client):
    make(client, assignee="w1")
    status(client, "INBOX-1", "IN_PROGRESS")
    r = status(client, "INBOX-1", "TODO")
    assert (r.json()["status"], r.json()["assignee"]) == ("TODO", "w1")


def test_status_change_can_reassign(client):
    make(client, assignee="w1")
    r = status(client, "INBOX-1", "IN_PROGRESS", assignee="w2")
    assert r.json()["assignee"] == "w2"
    r = status(client, "INBOX-1", "TODO", assignee=None)  # null keeps current
    assert r.json()["assignee"] == "w2"


def test_start_waits_until_dependencies_done(client):
    make(client, assignee="w1")
    t2 = make(client, assignee="w2", depends=["INBOX-1"])
    assert t2["status"] == "WAITING"
    r = status(client, "INBOX-2", "IN_PROGRESS")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENCIES_NOT_DONE"
    assert r.json()["error"]["pending"] == ["INBOX-1"]

    status(client, "INBOX-1", "IN_PROGRESS")
    status(client, "INBOX-1", "DONE")
    assert client.get("/tasks/INBOX-2").json()["status"] == "TODO"
    assert status(client, "INBOX-2", "IN_PROGRESS").status_code == 200


def test_assignee_can_change_while_in_progress(client):
    make(client, assignee="w1")
    status(client, "INBOX-1", "IN_PROGRESS")
    r = client.patch("/tasks/INBOX-1", json={"assignee": "w2"})
    assert r.status_code == 200
    assert r.json()["assignee"] == "w2"
    r = client.patch("/tasks/INBOX-1", json={"assignee": None})
    assert r.status_code == 422


# ---------- concurrency ----------

def test_version_conflict(client):
    make(client, assignee="w1")
    # Two workers read version 1; only the first claim wins.
    assert status(client, "INBOX-1", "IN_PROGRESS", expected_version=1).status_code == 200
    r = status(client, "INBOX-1", "IN_PROGRESS", assignee="w2", expected_version=1)
    assert r.status_code == 409
    assert r.json()["error"]["code"] in {"VERSION_CONFLICT", "INVALID_TRANSITION"}

    r = client.patch("/tasks/INBOX-1", json={"goal": "y", "expected_version": 1})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "VERSION_CONFLICT"
    assert r.json()["error"]["current_version"] == 2
