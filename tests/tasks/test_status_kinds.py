"""Tasks read statuses by kind from the DB (docs/design/statuses.md K1, K7, 5.9)."""

from helpers import error, get, history, make, status

DEFAULT_IDS = ["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]


def backlog_default(client, position=15):
    """Add a `ready` status BACKLOG and make it the ready default."""
    r = client.post("/statuses", json={"id": "BACKLOG", "kind": "ready", "position": position})
    assert r.status_code == 201, r.text
    r = client.patch("/statuses/BACKLOG", json={"default": True})
    assert r.status_code == 200, r.text


def test_status_kind_on_default_statuses(client):
    t = make(client)
    assert (t["status"], t["status_kind"]) == ("TODO", "ready")
    w = make(client, depends=[t["id"]])
    assert (w["status"], w["status_kind"]) == ("WAITING", "waiting")


def test_new_ready_default_is_used_for_new_tasks(client):
    backlog_default(client)
    t = make(client)
    assert (t["status"], t["status_kind"]) == ("BACKLOG", "ready")
    assert get(client, t["id"])["status_kind"] == "ready"
    assert [x["id"] for x in client.get("/tasks?status=BACKLOG").json()] == [t["id"]]
    assert client.get("/tasks?status=TODO").json() == []
    assert [x["id"] for x in client.get("/tasks?kind=ready").json()] == [t["id"]]
    board = client.get("/board").json()
    assert list(board) == ["WAITING", "BACKLOG", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]
    assert [x["id"] for x in board["BACKLOG"]] == [t["id"]]
    assert board["TODO"] == []


def test_kind_filter_matches_every_status_of_the_kind(client):
    old = make(client)  # TODO
    backlog_default(client)
    new = make(client)  # BACKLOG
    waiting = make(client, depends=[old["id"]])
    assert [x["id"] for x in client.get("/tasks?kind=ready").json()] == [old["id"], new["id"]]
    assert [x["id"] for x in client.get("/tasks?kind=waiting").json()] == [waiting["id"]]
    assert client.get("/tasks?kind=done").json() == []
    # AND with the other filters
    assert [x["id"] for x in client.get("/tasks?kind=ready&status=TODO").json()] == [old["id"]]
    assert client.get("/tasks?kind=ready&assignee=nobody").json() == []


def test_unknown_status_filter_is_validation_error(client):
    r = client.get("/tasks?status=NOPE")
    assert error(r) == (422, "VALIDATION_ERROR")
    detail = r.json()["error"]["details"][0]
    assert (detail["field"], detail["type"]) == ("status", "unknown_status")


def test_unknown_kind_filter_is_validation_error(client):
    r = client.get("/tasks?kind=nope")
    assert error(r) == (422, "VALIDATION_ERROR")
    assert r.json()["error"]["details"][0]["field"] == "kind"


def test_board_default_columns_unchanged(client):
    assert list(client.get("/board").json()) == DEFAULT_IDS


def test_board_column_follows_status_position(client):
    client.post("/statuses", json={"id": "LATER", "kind": "ready", "position": 99})
    client.post("/statuses", json={"id": "AAA", "kind": "ready", "position": 20})  # ties sort by id
    assert list(client.get("/board").json()) == [
        "WAITING", "AAA", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE", "LATER",
    ]


def test_dependency_done_moves_waiting_task_to_ready_default(client):
    dep = make(client)
    t = make(client, depends=[dep["id"]])
    assert t["status"] == "WAITING"
    backlog_default(client)
    assert status(client, dep["id"], "IN_PROGRESS").status_code == 200
    assert status(client, dep["id"], "DONE").status_code == 200
    after = get(client, t["id"])
    assert (after["status"], after["status_kind"]) == ("BACKLOG", "ready")
    assert history(client, t["id"])[-1]["type"] == "ready"
