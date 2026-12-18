"""Issues: a backlog of work, linked to the jobs that hand it to sessions."""

import pytest

KEYS = {"id", "project_ids", "title", "body", "state", "close_reason", "created_at", "updated_at", "closed_at", "parent_id"}


@pytest.fixture
def lab2(client, lab):
    r = client.post("/projects", json={"id": "lab2", "name": "Lab 2", "repo": "me/lab2", "routine_id": "trig_1"})
    assert r.status_code == 201, r.text


@pytest.fixture
def new_issue(client, lab):
    """new_issue(**fields) creates an issue and returns its id."""
    def run(**fields):
        r = client.post("/issues", json={"project_ids": ["lab"], "title": "Slow search", "body": "It takes seconds",
                                         **fields})
        assert r.status_code == 201, r.text
        return r.json()["id"]
    return run


def snapshot(client):
    with client.app.state.db.transaction() as conn:
        return [[tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in ("issues", "jobs", "events", "issue_revisions")]


def test_an_issue(client, lab, clock):
    r = client.post("/issues", json={"project_ids": ["lab"], "title": "  Slow search ", "body": " It takes seconds\n"})
    assert r.status_code == 201
    assert r.json() == {"id": 1, "project_ids": ["lab"], "title": "Slow search", "body": "It takes seconds",
                        "state": "open", "close_reason": None, "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z", "closed_at": None, "parent_id": None}
    assert client.get("/issues/1").json() == {**r.json(), "jobs": [], "children": [], "events": [
        {"id": 2, "item_type": "issue", "item_id": "1", "action": "created", "detail": "", "actor": "admin-env",
         "at": "2026-01-01T00:00:00Z"}]}
    assert client.get("/issues/2").status_code == 404


@pytest.mark.parametrize("change, status", [
    ({"project_ids": []}, 400), ({"project_ids": ["lab", "lab"]}, 400), ({"project_ids": ["lab", "none"]}, 404),
    ({"project_ids": "lab"}, 400), ({"title": " "}, 400), ({"title": "a\nb"}, 400), ({"title": "x" * 201}, 400),
    ({"body": " \n"}, 400), ({"body": "x" * 8001}, 400), ({"extra": 1}, 400), ({"state": "closed"}, 400),
])
def test_bad_issues_are_refused(client, lab, change, status):
    body = {"project_ids": ["lab"], "title": "t", "body": "b", **change}
    assert client.post("/issues", json=body).status_code == status
    assert client.get("/issues").json()["total_length"] == 0
    assert client.post("/issues", json={k: v for k, v in body.items() if k != "title"}).status_code == 400


def test_limits_are_inclusive(client, lab):
    r = client.post("/issues", json={"project_ids": ["lab"], "title": "x" * 200, "body": "y" * 8000})
    assert r.status_code == 201 and r.json()["id"] == 1


def test_update(client, lab2, new_issue, clock):
    issue_id = new_issue()
    clock.advance(minutes=1)
    r = client.patch(f"/issues/{issue_id}", json={"project_ids": ["lab2", "lab"], "title": "Fast search"})
    assert r.status_code == 200
    got = r.json()
    assert (got["project_ids"], got["title"], got["body"]) == (["lab2", "lab"], "Fast search", "It takes seconds")
    assert (got["created_at"], got["updated_at"]) == ("2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z")
    before = snapshot(client)
    for patch, status in [({"title": None}, 400), ({"body": ""}, 400), ({"project_ids": []}, 400),
                          ({"project_ids": ["lab", "lab"]}, 400), ({"project_ids": ["none"]}, 404), ({"x": 1}, 400)]:
        assert client.patch(f"/issues/{issue_id}", json=patch).status_code == status, patch
    assert client.patch("/issues/9", json={"title": "t"}).status_code == 404
    assert snapshot(client) == before


def test_a_project_with_a_linked_job_stays(client, lab2, new_issue, add):
    issue_id = new_issue(project_ids=["lab", "lab2"])
    add(issue_id=issue_id)
    before = snapshot(client)
    r = client.patch(f"/issues/{issue_id}", json={"project_ids": ["lab2"], "title": "Other"})
    assert r.status_code == 409
    assert snapshot(client) == before
    assert client.patch(f"/issues/{issue_id}", json={"project_ids": ["lab"]}).json()["project_ids"] == ["lab"]


def test_close_and_reopen(client, new_issue, clock):
    issue_id = new_issue()
    post = lambda action, **body: client.post(f"/issues/{issue_id}/{action}", **body)  # noqa: E731
    assert post("reopen").status_code == 409
    for body in ({}, {"reason": "fixed"}, {"reason": None}):
        assert post("close", json=body).status_code == 400
    assert post("close").status_code == 400  # no body
    clock.advance(hours=1)
    closed = post("close", json={"reason": "done"}).json()
    assert (closed["state"], closed["close_reason"], closed["closed_at"]) == ("closed", "done", "2026-01-01T01:00:00Z")
    assert closed["updated_at"] == closed["closed_at"]
    before = snapshot(client)
    assert post("close", json={"reason": "dropped"}).status_code == 409
    assert snapshot(client) == before
    reopened = post("reopen").json()
    assert (reopened["state"], reopened["close_reason"], reopened["closed_at"]) == ("open", None, None)
    assert post("close", json={"reason": "dropped"}).json()["close_reason"] == "dropped"
    assert client.post("/issues/9/close", json={"reason": "done"}).status_code == 404
    assert client.post("/issues/9/reopen").status_code == 404


@pytest.mark.parametrize("state, status", [
    ("queued", 409), ("running", 409), ("checking", 409), ("staged", 200), ("released", 200), ("failed", 200),
    ("cancelled", 200),
])
def test_an_issue_with_active_work_stays_open(client, new_issue, add, state, status):
    issue_id = new_issue()
    job_id = add(issue_id=issue_id)
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))
    before = snapshot(client)
    assert client.post(f"/issues/{issue_id}/close", json={"reason": "done"}).status_code == status
    if status == 409:
        assert snapshot(client) == before


def test_link_jobs(client, lab2, new_issue, add, job):
    issue_id, other = new_issue(), new_issue(project_ids=["lab2"])
    plain = add()
    assert job(plain)["issue_id"] is None
    linked = add(issue_id=issue_id)
    assert job(linked)["issue_id"] == issue_id
    base = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"]}
    assert client.post("/jobs", json={**base, "issue_id": other}).status_code == 400
    assert client.post("/jobs", json={**base, "issue_id": 99}).status_code == 404

    put = lambda job_id, **body: client.put(f"/jobs/{job_id}/issue", json=body)  # noqa: E731
    r = put(plain, issue_id=issue_id)
    assert r.status_code == 200 and r.json()["issue_id"] == issue_id
    assert client.get(f"/issues/{issue_id}").json()["jobs"] == [
        {"id": plain, "title": "Add divide", "state": "queued"}, {"id": linked, "title": "Add divide", "state": "queued"}]
    before = snapshot(client)
    assert put(plain, issue_id=other).status_code == 400
    assert put(plain, issue_id=99).status_code == 404
    assert put(99, issue_id=issue_id).status_code == 404
    assert put(plain).status_code == 400
    assert put(plain, issue_id="x").status_code == 400
    assert snapshot(client) == before
    assert put(plain, issue_id=None).json()["issue_id"] is None
    assert [j["id"] for j in client.get(f"/issues/{issue_id}").json()["jobs"]] == [linked]
    assert job(plain)["events"][-1]["detail"] == "no issue"


def test_a_revision_keeps_the_issue(client, new_issue, add):
    issue_id = new_issue()
    original = add(issue_id=issue_id)
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = 'staged' WHERE id = ?", (original,))
    new = client.post(f"/jobs/{original}/revise", json={"change": "c", "criteria": ["c"]}).json()
    assert new["issue_id"] == issue_id
    assert client.put(f"/jobs/{new['id']}/issue", json={"issue_id": None}).json()["issue_id"] is None
    plain = add()
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = 'staged' WHERE id = ?", (plain,))
    assert client.post(f"/jobs/{plain}/revise", json={"change": "c", "criteria": ["c"]}).json()["issue_id"] is None


def test_list(client, lab2, new_issue):
    a = new_issue(title="Booking page", body="예약 화면")
    b = new_issue(project_ids=["lab2"], title="Login")
    c = new_issue(project_ids=["lab2", "lab"], title="Logout", body="100%")
    client.post(f"/issues/{b}/close", json={"reason": "done"})
    ids = lambda **q: [i["id"] for i in client.get("/issues", params=q).json()["contents"]]  # noqa: E731
    assert ids() == [c, b, a]
    assert ids(project_id="lab") == [c, a] and ids(project_id="lab2") == [c, b] and ids(project_id="la") == []
    assert ids(state="closed") == [b] and ids(state="open") == [c, a]
    assert ids(q="예약") == [a] and ids(q="LOG") == [c, b] and ids(q="%") == [c] and ids(q="_") == []
    assert ids(q="log", state="open", project_id="lab") == [c]


def test_pages(client, new_issue):
    for _ in range(5):
        new_issue()
    page = lambda **q: client.get("/issues", params=q).json()  # noqa: E731
    first = page(size=2)
    assert [i["id"] for i in first["contents"]] == [5, 4]
    assert {k: v for k, v in first.items() if k != "contents"} == {
        "page": 1, "size": 2, "content_length": 2, "total_length": 5, "total_pages": 3}
    assert set(first["contents"][0]) == KEYS
    last = page(size=2, page=3)
    assert [i["id"] for i in last["contents"]] == [1] and last["content_length"] == 1
    past = page(size=2, page=4)
    assert past["contents"] == [] and (past["content_length"], past["total_length"], past["page"]) == (0, 5, 4)
    default = page()
    assert (default["page"], default["size"], default["total_pages"]) == (1, 20, 1)
    assert page(size=100)["size"] == 100
    none = page(state="closed")
    assert (none["contents"], none["total_length"], none["total_pages"]) == ([], 0, 0)


@pytest.mark.parametrize("query", [
    {"page": 0}, {"page": -1}, {"page": "x"}, {"page": "1.5"}, {"page": "1.0"}, {"page": ""}, {"size": 0},
    {"size": 101}, {"size": "ten"}, {"state": "done"}, {"limit": 5},
])
def test_bad_pages_are_refused(client, new_issue, query):
    new_issue()
    r = client.get("/issues", params=query)
    assert r.status_code == 400 and "error" in r.json()


def test_scopes(client):
    r = client.post("/auth/tokens", json={"name": "reader", "scope": "read"})
    assert r.status_code == 201, r.text
    reader = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/issues", headers=reader).status_code == 200
    assert client.post("/issues", json={}, headers=reader).status_code == 403
    assert client.put("/jobs/1/issue", json={"issue_id": None}, headers=reader).status_code == 403
