"""Issue trees: a parent issue and its child issues."""

import pytest


@pytest.fixture
def new_issue(client, lab):
    """new_issue(parent_id=None, **fields) creates an issue and returns its id."""
    def run(parent_id=None, **fields):
        r = client.post("/issues", json={"project_ids": ["lab"], "title": "Part", "body": "b", "parent_id": parent_id,
                                         **fields})
        assert r.status_code == 201, r.text
        return r.json()["id"]
    return run


@pytest.fixture
def chain(new_issue):
    """chain(n) creates n issues, each the child of the one before; returns their ids, top first."""
    def run(n, parent_id=None):
        ids = []
        for _ in range(n):
            ids.append(new_issue(parent_id=ids[-1] if ids else parent_id))
        return ids
    return run


def snapshot(client):
    with client.app.state.db.transaction() as conn:
        return [tuple(r) for r in conn.execute("SELECT * FROM issues")]


def error(r):
    return r.status_code, r.json()["error"]["code"]


def patch(client, issue_id, **body):
    return client.patch(f"/issues/{issue_id}", json=body)


def close(client, issue_id, reason="done"):
    return client.post(f"/issues/{issue_id}/close", json={"reason": reason})


def test_create_under_a_parent(client, lab, new_issue):
    top = new_issue()
    assert client.get(f"/issues/{top}").json()["parent_id"] is None
    r = client.post("/issues", json={"project_ids": ["lab"], "title": "Child", "body": "b", "parent_id": top})
    assert r.status_code == 201 and r.json()["parent_id"] == top
    assert client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b"}).json()["parent_id"] is None
    before = snapshot(client)
    assert error(client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b", "parent_id": 99})) == (
        404, "ISSUE_NOT_FOUND")
    assert client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b", "parent_id": "x"}).status_code == 400
    assert snapshot(client) == before


def test_parent_and_child_may_concern_different_projects(client, lab, new_issue):
    assert client.post("/projects", json={"id": "lab2", "name": "Lab 2", "repo": "me/lab2", "routine_id": "trig_1"}).status_code == 201
    top = new_issue(project_ids=["lab2"])
    assert client.get(f"/issues/{new_issue(parent_id=top)}").json()["project_ids"] == ["lab"]


def test_detail_lists_direct_children(client, new_issue):
    top = new_issue()
    a, b = new_issue(parent_id=top, title="A"), new_issue(parent_id=top, title="B")
    grandchild = new_issue(parent_id=a)
    close(client, b, "dropped")
    detail = client.get(f"/issues/{top}").json()
    assert detail["children"] == [{"id": a, "title": "A", "state": "open"}, {"id": b, "title": "B", "state": "closed"}]
    assert client.get(f"/issues/{a}").json()["children"] == [{"id": grandchild, "title": "Part", "state": "open"}]
    assert client.get(f"/issues/{grandchild}").json()["children"] == []


def test_change_and_detach_the_parent(client, new_issue, clock):
    a, b = new_issue(), new_issue()
    child = new_issue(parent_id=a)
    clock.advance(minutes=1)
    r = patch(client, child, parent_id=b)
    assert r.status_code == 200 and r.json()["parent_id"] == b and r.json()["updated_at"] == "2026-01-01T00:01:00Z"
    assert client.get(f"/issues/{a}").json()["children"] == []
    assert patch(client, child, title="Renamed").json()["parent_id"] == b  # omitted: unchanged
    assert patch(client, child, parent_id=None).json()["parent_id"] is None
    assert client.get(f"/issues/{b}").json()["children"] == []
    before = snapshot(client)
    assert error(patch(client, child, parent_id=99)) == (404, "ISSUE_NOT_FOUND")
    assert error(patch(client, child, parent_id=b, title=" ")) == (400, "INVALID_REQUEST")
    assert snapshot(client) == before


def test_a_cycle_is_refused(client, new_issue, chain):
    a, b, c = chain(3)
    before = snapshot(client)
    assert error(patch(client, a, parent_id=a)) == (400, "ISSUE_CYCLE")
    assert error(patch(client, a, parent_id=b)) == (400, "ISSUE_CYCLE")
    assert error(patch(client, a, parent_id=c)) == (400, "ISSUE_CYCLE")  # A -> B -> C -> A
    lone = new_issue()
    assert error(patch(client, lone, parent_id=lone)) == (400, "ISSUE_CYCLE")
    assert snapshot(client)[:3] == before
    assert patch(client, c, parent_id=a).status_code == 200  # C to A's level 2: no cycle


def test_depth_is_limited_to_8_levels(client, new_issue, chain):
    ids = chain(8)
    before = snapshot(client)
    assert error(client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b", "parent_id": ids[-1]})) == (
        400, "ISSUE_TOO_DEEP")
    assert snapshot(client) == before
    lone = new_issue()
    assert error(patch(client, lone, parent_id=ids[-1])) == (400, "ISSUE_TOO_DEEP")
    assert patch(client, lone, parent_id=ids[-2]).json()["parent_id"] == ids[-2]  # level 8


def test_moving_takes_the_subtree_and_counts_its_depth(client, new_issue, chain):
    target = chain(5)  # levels 1..5
    subtree = chain(4)  # levels 1..4; under level 5 its deepest would be level 9
    side = new_issue(parent_id=subtree[0])
    before = snapshot(client)
    assert error(patch(client, subtree[0], parent_id=target[-1])) == (400, "ISSUE_TOO_DEEP")
    assert error(patch(client, subtree[0], parent_id=target[-1], title="Moved")) == (400, "ISSUE_TOO_DEEP")
    assert snapshot(client) == before
    r = patch(client, subtree[0], parent_id=target[-2])  # deepest: level 4 + 4 = 8
    assert r.status_code == 200
    assert client.get(f"/issues/{subtree[1]}").json()["parent_id"] == subtree[0]  # the subtree came along
    assert client.get(f"/issues/{side}").json()["parent_id"] == subtree[0]
    assert error(patch(client, side, parent_id=subtree[-1])) == (400, "ISSUE_TOO_DEEP")  # level 9


@pytest.mark.parametrize("reason", ["done", "dropped"])
def test_an_issue_with_an_open_child_stays_open(client, new_issue, reason):
    top = new_issue()
    a, b = new_issue(parent_id=top), new_issue(parent_id=top)
    grandchild = new_issue(parent_id=a)
    before = snapshot(client)
    assert error(close(client, top, reason)) == (409, "ISSUE_HAS_OPEN_CHILD")
    assert error(close(client, a, reason)) == (409, "ISSUE_HAS_OPEN_CHILD")
    assert snapshot(client) == before
    for issue_id in (grandchild, a, b):
        assert close(client, issue_id, reason).status_code == 200
    assert close(client, top, reason).json()["state"] == "closed"


def test_no_open_issue_under_a_closed_one(client, new_issue):
    closed = new_issue()
    child = new_issue(parent_id=closed)
    close(client, child)
    close(client, closed)
    open_issue = new_issue()
    before = snapshot(client)
    assert error(client.post(f"/issues/{child}/reopen")) == (409, "ISSUE_PARENT_CLOSED")
    assert error(client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b", "parent_id": closed})) == (
        409, "ISSUE_PARENT_CLOSED")
    assert error(patch(client, open_issue, parent_id=closed)) == (409, "ISSUE_PARENT_CLOSED")
    assert snapshot(client) == before

    other_closed = new_issue()
    close(client, other_closed)
    assert patch(client, other_closed, parent_id=closed).json()["parent_id"] == closed  # closed under closed
    assert patch(client, child, parent_id=None).json()["parent_id"] is None
    assert client.post(f"/issues/{child}/reopen").json()["state"] == "open"  # top-level now
    assert client.post(f"/issues/{closed}/reopen").json()["state"] == "open"
    assert client.post(f"/issues/{other_closed}/reopen").json()["state"] == "open"


def test_list_by_parent(client, new_issue):
    top, other = new_issue(), new_issue()
    a, b = new_issue(parent_id=top), new_issue(parent_id=top)
    grandchild = new_issue(parent_id=a)
    close(client, b)
    ids = lambda **q: [i["id"] for i in client.get("/issues", params=q).json()["contents"]]  # noqa: E731
    assert ids(parent_id=top) == [b, a]
    assert ids(parent_id=a) == [grandchild]
    assert ids(parent_id=grandchild) == [] and ids(parent_id=99) == [] and ids(parent_id=2**63) == []
    assert ids(top_level=True) == [other, top]
    assert ids(top_level=False) == ids() == [grandchild, b, a, other, top]
    assert ids(parent_id=top, state="open") == [a]
    assert ids(parent_id=top, top_level=True) == []
    assert all("parent_id" in i for i in client.get("/issues").json()["contents"])
    for bad in ({"parent_id": "x"}, {"top_level": "maybe"}):
        assert client.get("/issues", params=bad).status_code == 400
