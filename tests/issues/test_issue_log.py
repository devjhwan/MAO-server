"""The log of an issue (events) and the history of its title and body (revisions)."""

import pytest

from board.core.events import record


@pytest.fixture
def lab2(client, lab):
    assert client.post("/projects", json={"id": "lab2", "name": "Lab 2", "repo": "me/lab2",
                                          "routine_id": "trig_1"}).status_code == 201


@pytest.fixture
def new_issue(client, lab):
    def run(**fields):
        r = client.post("/issues", json={"project_ids": ["lab"], "title": "Slow search", "body": "It takes seconds",
                                         **fields})
        assert r.status_code == 201, r.text
        return r.json()["id"]
    return run


def issue_events(client, issue_id):
    return [(e["item_type"], e["item_id"], e["action"], e["detail"]) for e in client.get(f"/issues/{issue_id}").json()["events"]]


def test_every_action_is_recorded(client, lab2, new_issue):
    parent = new_issue(title="Parent")
    issue_id = new_issue()
    assert client.patch(f"/issues/{issue_id}", json={"title": "Fast search"}).status_code == 200
    assert client.patch(f"/issues/{issue_id}", json={"parent_id": parent}).status_code == 200
    assert client.patch(f"/issues/{issue_id}", json={"parent_id": None}).status_code == 200
    assert client.patch(f"/issues/{issue_id}", json={"project_ids": ["lab", "lab2"]}).status_code == 200
    assert client.post(f"/issues/{issue_id}/close", json={"reason": "dropped"}).status_code == 200
    assert client.post(f"/issues/{issue_id}/reopen").status_code == 200
    s = str(issue_id)
    assert issue_events(client, issue_id) == [
        ("issue", s, "created", ""),
        ("issue", s, "edited", "revision 3"),
        ("issue", s, "parent_changed", f"none → {parent}"),
        ("issue", s, "parent_changed", f"{parent} → none"),
        ("issue", s, "projects_changed", "lab → lab, lab2"),
        ("issue", s, "closed", "dropped"),
        ("issue", s, "reopened", ""),
    ]
    assert {e["actor"] for e in client.get(f"/issues/{issue_id}").json()["events"]} == {"admin-env"}


def test_one_patch_records_each_change(client, lab2, new_issue):
    parent = new_issue()
    issue_id = new_issue()
    r = client.patch(f"/issues/{issue_id}", json={"body": "New", "parent_id": parent, "project_ids": ["lab2"]})
    assert r.status_code == 200
    assert [e[2:] for e in issue_events(client, issue_id)] == [
        ("created", ""), ("edited", "revision 3"), ("parent_changed", f"none → {parent}"),
        ("projects_changed", "lab → lab2")]


def test_nothing_changed_records_nothing(client, new_issue):
    issue_id = new_issue()
    patch = {"title": "Slow search", "body": " It takes seconds ", "project_ids": ["lab"], "parent_id": None}
    assert client.patch(f"/issues/{issue_id}", json=patch).status_code == 200
    assert [e[2] for e in issue_events(client, issue_id)] == ["created"]
    assert len(client.get(f"/issues/{issue_id}/revisions").json()) == 1


def test_revisions(client, new_issue, clock):
    issue_id = new_issue()
    other = new_issue(title="Other")
    clock.advance(minutes=1)
    client.patch(f"/issues/{issue_id}", json={"body": "Now it is quick"})
    r = client.get(f"/issues/{issue_id}/revisions")
    assert r.status_code == 200
    assert r.json() == [
        {"id": 1, "title": "Slow search", "actor": "admin-env", "at": "2026-01-01T00:00:00Z"},
        {"id": 3, "title": "Slow search", "actor": "admin-env", "at": "2026-01-01T00:01:00Z"},
    ]
    assert client.get(f"/issues/{issue_id}/revisions/1").json() == {
        "id": 1, "issue_id": issue_id, "title": "Slow search", "body": "It takes seconds", "actor": "admin-env",
        "at": "2026-01-01T00:00:00Z"}
    assert client.get(f"/issues/{issue_id}/revisions/3").json()["body"] == "Now it is quick"
    assert client.get(f"/issues/{other}/revisions/2").json()["title"] == "Other"


@pytest.mark.parametrize("path", ["/issues/9/revisions", "/issues/9/revisions/1", "/issues/1/revisions/2",
                                  "/issues/1/revisions/9", "/issues/1/revisions/99999999999999999999",
                                  "/issues/99999999999999999999/revisions"])
def test_missing_revisions(client, new_issue, path):
    new_issue()
    new_issue()  # revision 2 is of issue 2
    r = client.get(path)
    assert r.status_code == 404
    assert r.json()["error"]["code"] in ("ISSUE_NOT_FOUND", "REVISION_NOT_FOUND")


def test_linked_jobs_show_only_their_milestones(app, client, new_issue, add):
    issue_id = new_issue()
    job_id = add(issue_id=issue_id)
    unlinked = add()
    with app.state.db.transaction(write=True) as conn:
        for action, detail in [("running", ""), ("checking", "test: pending"),
                               ("checking", "needs a person to merge: changes .github/x"), ("amended", "{}"),
                               ("staged", ""), ("released", ""), ("failed", "x"), ("cancelled", ""), ("note", "")]:
            record(conn, "job", job_id, action, detail)
        record(conn, "job", unlinked, "staged")
    assert client.patch(f"/issues/{issue_id}", json={"title": "Fast search"}).status_code == 200
    j = str(job_id)
    assert issue_events(client, issue_id) == [
        ("issue", str(issue_id), "created", ""),
        ("job", j, "queued", ""),
        ("job", j, "checking", "needs a person to merge: changes .github/x"),
        ("job", j, "staged", ""), ("job", j, "released", ""), ("job", j, "failed", "x"), ("job", j, "cancelled", ""),
        ("issue", str(issue_id), "edited", "revision 2"),
    ]


def test_read_scope_reads_the_log(client, new_issue):
    issue_id = new_issue()
    token = client.post("/auth/tokens", json={"name": "reader", "scope": "read"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    for path in (f"/issues/{issue_id}", f"/issues/{issue_id}/revisions", f"/issues/{issue_id}/revisions/1",
                 "/projects/lab"):
        assert client.get(path, headers=h).status_code == 200, path
