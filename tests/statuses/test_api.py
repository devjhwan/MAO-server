"""/statuses and /transitions CRUD (docs/design/statuses.md 5.6)."""

from helpers import error, make

DEFAULT_IDS = ["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]


def new_status(client, **fields):
    r = client.post("/statuses", json={"id": "BACKLOG", "kind": "ready", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def new_transition(client, **fields):
    r = client.post("/transitions", json={"id": "t1", "from_status": "IN_PROGRESS", "to_status": "IN_PROGRESS", **fields})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- statuses ----------

def test_list_and_get_statuses(client):
    listed = client.get("/statuses").json()
    assert [s["id"] for s in listed] == DEFAULT_IDS
    todo = client.get("/statuses/TODO").json()
    assert todo == listed[1]
    assert {k: todo[k] for k in ("kind", "label", "position", "default", "version")} == {
        "kind": "ready", "label": "TODO", "position": 20, "default": True, "version": 1,
    }
    assert set(todo) == {"id", "kind", "label", "description", "position", "default", "version", "created_at", "updated_at"}


def test_create_status_defaults(client):
    s = new_status(client)
    assert s["label"] == "BACKLOG" and s["description"] == "" and s["default"] is False and s["version"] == 1
    assert s["position"] == 70  # max (DONE 60) + 10
    s2 = new_status(client, id="ICEBOX", label="Icebox", description="later", position=15)
    assert (s2["label"], s2["description"], s2["position"]) == ("Icebox", "later", 15)
    assert [s["id"] for s in client.get("/statuses").json()] == [
        "WAITING", "ICEBOX", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE", "BACKLOG",
    ]


def test_status_list_ties_sort_by_id(client):
    new_status(client, id="ZZZ", position=20)
    new_status(client, id="AAA", position=20)
    assert [s["id"] for s in client.get("/statuses").json()][1:4] == ["AAA", "TODO", "ZZZ"]


def test_status_not_found(client):
    assert error(client.get("/statuses/NOPE")) == (404, "STATUS_NOT_FOUND")
    assert error(client.patch("/statuses/NOPE", json={"label": "x"})) == (404, "STATUS_NOT_FOUND")
    assert error(client.delete("/statuses/NOPE")) == (404, "STATUS_NOT_FOUND")


def test_status_exists(client):
    r = client.post("/statuses", json={"id": "TODO", "kind": "ready"})
    assert error(r) == (409, "STATUS_EXISTS") and r.json()["error"]["field"] == "id"


def test_kind_is_singleton(client):
    for kind in ("waiting", "paused"):
        r = client.post("/statuses", json={"id": "EXTRA", "kind": kind})
        assert error(r) == (409, "KIND_IS_SINGLETON") and r.json()["error"]["field"] == "kind"


def test_create_status_validation(client):
    for body in (
        {"id": "lower", "kind": "ready"},
        {"id": "OK", "kind": "nope"},
        {"id": "OK", "kind": "ready", "label": ""},
        {"id": "OK", "kind": "ready", "label": "a\nb"},
        {"id": "OK", "kind": "ready", "extra": 1},
    ):
        assert error(client.post("/statuses", json=body)) == (422, "VALIDATION_ERROR"), body


def test_create_default_switches_previous(client):
    s = new_status(client, default=True)
    assert s["default"] is True and s["version"] == 1
    todo = client.get("/statuses/TODO").json()
    assert todo["default"] is False and todo["version"] == 2


def test_patch_default_switches_both_rows(client):
    new_status(client)
    r = client.patch("/statuses/BACKLOG", json={"default": True, "expected_version": 1})
    assert r.status_code == 200, r.text
    assert r.json()["default"] is True and r.json()["version"] == 2
    todo = client.get("/statuses/TODO").json()
    assert todo["default"] is False and todo["version"] == 2
    # other kinds untouched
    assert client.get("/statuses/DONE").json()["version"] == 1
    # true on the default again: no change
    assert client.patch("/statuses/BACKLOG", json={"default": True}).json()["version"] == 2


def test_default_required(client):
    for sid in ("TODO", "WAITING"):
        r = client.patch(f"/statuses/{sid}", json={"default": False})
        assert error(r) == (422, "DEFAULT_REQUIRED") and r.json()["error"]["field"] == "default"
    assert client.get("/statuses/TODO").json()["default"] is True
    # false on a non-default status: no change
    new_status(client)
    r = client.patch("/statuses/BACKLOG", json={"default": False})
    assert r.status_code == 200 and r.json()["version"] == 1


def test_patch_status_fields(client):
    r = client.patch("/statuses/TODO", json={"label": "To do", "description": "d", "position": 25})
    assert r.status_code == 200, r.text
    s = r.json()
    assert (s["label"], s["description"], s["position"], s["version"]) == ("To do", "d", 25, 2)
    assert client.patch("/statuses/TODO", json={"label": "To do"}).json()["version"] == 2  # unchanged
    for body in ({"kind": "done"}, {"id": "X"}, {"label": None}, {"position": None}, {"default": None}):
        assert error(client.patch("/statuses/TODO", json=body)) == (422, "VALIDATION_ERROR"), body


def test_status_version_conflict(client):
    r = client.patch("/statuses/TODO", json={"label": "x", "expected_version": 5})
    assert error(r) == (409, "VERSION_CONFLICT") and r.json()["error"]["current_version"] == 1
    new_status(client)
    assert error(client.delete("/statuses/BACKLOG?expected_version=2")) == (409, "VERSION_CONFLICT")
    assert client.delete("/statuses/BACKLOG?expected_version=1").status_code == 204


def test_status_is_default(client):
    for sid in ("TODO", "WAITING", "DONE"):
        assert error(client.delete(f"/statuses/{sid}")) == (409, "STATUS_IS_DEFAULT")
    # version is checked before default
    assert error(client.delete("/statuses/TODO?expected_version=9")) == (409, "VERSION_CONFLICT")


def test_status_in_use(client):
    make(client)
    make(client)
    new_status(client, default=True)  # TODO is no longer the default
    r = client.delete("/statuses/TODO")
    assert error(r) == (409, "STATUS_IN_USE") and r.json()["error"]["tasks"] == 2
    assert client.get("/statuses/TODO").status_code == 200


def test_delete_status_cascades_transitions(client):
    new_status(client)
    new_transition(client, id="from-backlog", from_status="BACKLOG", to_status="IN_PROGRESS")
    new_transition(client, id="to-backlog", from_status="IN_PROGRESS", to_status="BACKLOG")
    before = len(client.get("/transitions").json())
    assert client.delete("/statuses/BACKLOG").status_code == 204
    assert error(client.get("/statuses/BACKLOG")) == (404, "STATUS_NOT_FOUND")
    ids = [t["id"] for t in client.get("/transitions").json()]
    assert len(ids) == before - 2 and "from-backlog" not in ids and "to-backlog" not in ids


def test_status_edits_record_no_events(client):
    new_status(client, default=True)
    client.patch("/statuses/BACKLOG", json={"label": "B"})
    client.delete("/statuses/TODO")
    assert client.get("/events").json() == []


# ---------- transitions ----------

def test_list_and_get_transitions(client):
    listed = client.get("/transitions").json()
    # from position, then to position, then id
    assert [t["id"] for t in listed] == [
        "start", "resubmit", "release", "complete", "reject", "release-review", "approve",
        "release-paused", "reopen",
    ]
    approve = client.get("/transitions/approve").json()
    assert {k: approve[k] for k in ("from_status", "to_status", "rules", "version")} == {
        "from_status": "REVIEW", "to_status": "DONE", "rules": ["approve"], "version": 1,
    }
    assert approve in listed


def test_transition_order_ties_by_id(client):
    new_status(client, id="B2", kind="done")
    new_status(client, id="A2", kind="done", position=60)
    new_transition(client, id="zz", from_status="IN_PROGRESS", to_status="A2")
    ids = [t["id"] for t in client.get("/transitions").json() if t["from_status"] == "IN_PROGRESS"]
    # IN_PROGRESS -> TODO(20), A2(60), DONE(60), B2(70); A2 and DONE tie on position, A2 first by id
    assert ids == ["release", "zz", "complete"]


def test_create_transition(client):
    t = new_transition(client, description="hold")
    assert t == {**t, "id": "t1", "from_status": "IN_PROGRESS", "to_status": "IN_PROGRESS",
                 "rules": [], "description": "hold", "version": 1}
    assert client.get("/transitions/t1").json() == t


def test_transition_not_found(client):
    assert error(client.get("/transitions/nope")) == (404, "TRANSITION_NOT_FOUND")
    assert error(client.patch("/transitions/nope", json={"rules": []})) == (404, "TRANSITION_NOT_FOUND")
    assert error(client.delete("/transitions/nope")) == (404, "TRANSITION_NOT_FOUND")


def test_unknown_status(client):
    r = client.post("/transitions", json={"id": "x", "from_status": "NOPE", "to_status": "DONE"})
    assert error(r) == (422, "UNKNOWN_STATUS")
    assert r.json()["error"]["field"] == "from_status" and r.json()["error"]["status"] == "NOPE"
    r = client.post("/transitions", json={"id": "x", "from_status": "TODO", "to_status": "GONE"})
    assert error(r) == (422, "UNKNOWN_STATUS")
    assert r.json()["error"]["field"] == "to_status" and r.json()["error"]["status"] == "GONE"


def test_transition_exists(client):
    assert error(client.post("/transitions", json={"id": "start", "from_status": "DONE", "to_status": "DONE"})) == (
        409, "TRANSITION_EXISTS")
    assert error(client.post("/transitions", json={"id": "other", "from_status": "TODO", "to_status": "IN_PROGRESS"})) == (
        409, "TRANSITION_EXISTS")


def test_automatic_status(client):
    cases = [
        ("TODO", "WAITING", "to_status"),
        ("TODO", "PAUSED", "to_status"),
        ("WAITING", "TODO", "from_status"),
        ("PAUSED", "IN_PROGRESS", "to_status"),
    ]
    for frm, to, field in cases:
        r = client.post("/transitions", json={"id": "x", "from_status": frm, "to_status": to})
        assert error(r) == (422, "AUTOMATIC_STATUS"), (frm, to)
        assert r.json()["error"]["field"] == field


def test_rule_not_applicable(client):
    r = client.post("/transitions", json={"id": "x", "from_status": "DONE", "to_status": "DONE", "rules": ["approve"]})
    assert error(r) == (422, "RULE_NOT_APPLICABLE")
    assert r.json()["error"]["field"] == "rules" and r.json()["error"]["rule"] == "approve"
    # PATCH rechecks rules against the transition's kinds
    r = client.patch("/transitions/start", json={"rules": ["reject"]})
    assert error(r) == (422, "RULE_NOT_APPLICABLE") and r.json()["error"]["rule"] == "reject"
    assert client.get("/transitions/start").json()["rules"] == []


def test_create_transition_validation(client):
    for body in (
        {"id": "Bad", "from_status": "TODO", "to_status": "DONE"},
        {"id": "x", "from_status": "TODO", "to_status": "DONE", "rules": ["nope"]},
        {"id": "x", "from_status": "DONE", "to_status": "DONE", "rules": []} | {"extra": 1},
    ):
        assert error(client.post("/transitions", json=body)) == (422, "VALIDATION_ERROR"), body
    r = client.patch("/transitions/complete", json={"rules": ["review_gate", "review_gate"]})
    assert error(r) == (422, "VALIDATION_ERROR")
    for body in ({"from_status": "DONE"}, {"rules": None}, {"description": None}):
        assert error(client.patch("/transitions/start", json=body)) == (422, "VALIDATION_ERROR"), body


def test_patch_transition(client):
    r = client.patch("/transitions/complete", json={"rules": [], "description": "no gate", "expected_version": 1})
    assert r.status_code == 200, r.text
    t = r.json()
    assert (t["rules"], t["description"], t["version"]) == ([], "no gate", 2)
    assert client.patch("/transitions/complete", json={"rules": []}).json()["version"] == 2  # unchanged
    r = client.patch("/transitions/complete", json={"rules": ["review_gate"]})
    assert r.json()["rules"] == ["review_gate"] and r.json()["version"] == 3


def test_transition_version_conflict(client):
    r = client.patch("/transitions/start", json={"description": "x", "expected_version": 2})
    assert error(r) == (409, "VERSION_CONFLICT") and r.json()["error"]["current_version"] == 1
    assert error(client.delete("/transitions/start?expected_version=2")) == (409, "VERSION_CONFLICT")
    assert client.delete("/transitions/start?expected_version=1").status_code == 204
    assert error(client.get("/transitions/start")) == (404, "TRANSITION_NOT_FOUND")
    assert client.get("/statuses/TODO").status_code == 200  # statuses stay


def test_transition_edits_record_no_events(client):
    new_transition(client)
    client.patch("/transitions/t1", json={"description": "x"})
    client.delete("/transitions/t1")
    assert client.get("/events").json() == []
