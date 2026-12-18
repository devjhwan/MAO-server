import pytest


def test_search(client, add):
    a, b = add("Booking page", request="예약 화면"), add("Login")
    ids = lambda **q: [j["id"] for j in client.get("/jobs", params=q).json()["contents"]]  # noqa: E731
    assert ids() == [b, a]
    assert ids(q="예약") == [a] and ids(q="booking") == [a] and ids(q="%") == []
    client.post(f"/jobs/{b}/cancel")
    assert ids(state="cancelled") == [b] and ids(project_id="other") == [] and ids(size=1) == [b]


def test_pages(client, add):
    ids = [add(f"Job {n}") for n in range(5)][::-1]
    page = lambda **q: client.get("/jobs", params=q).json()  # noqa: E731
    first = page(size=2)
    assert [j["id"] for j in first["contents"]] == ids[:2]
    assert {k: v for k, v in first.items() if k != "contents"} == {
        "page": 1, "size": 2, "content_length": 2, "total_length": 5, "total_pages": 3}
    assert [j["id"] for j in page(size=2, page=3)["contents"]] == ids[4:]
    past = page(size=2, page=4)
    assert past["contents"] == [] and (past["content_length"], past["total_length"], past["page"]) == (0, 5, 4)
    default = page()
    assert (default["page"], default["size"], default["total_pages"]) == (1, 20, 1)
    client.post(f"/jobs/{ids[0]}/cancel")
    cancelled = page(state="cancelled", size=1)
    assert [j["id"] for j in cancelled["contents"]] == [ids[0]] and cancelled["total_length"] == 1
    none = page(project_id="other")
    assert (none["contents"], none["total_length"], none["total_pages"]) == ([], 0, 0)


def test_filter_by_issue(client, add):
    issue = lambda: client.post("/issues", json={"project_ids": ["lab"], "title": "T", "body": "B"}).json()["id"]  # noqa: E731
    one, two = issue(), issue()
    a, b, c = add("Booking page", issue_id=one), add("Login", issue_id=two), add("Booking list", issue_id=one)
    add("Booking alone")
    page = lambda **q: client.get("/jobs", params=q).json()  # noqa: E731
    ids = lambda **q: [j["id"] for j in page(**q)["contents"]]  # noqa: E731
    assert ids(issue_id=one) == [c, a] and ids(issue_id=str(two)) == [b]
    assert ids(issue_id=one, q="page") == [a] and ids(issue_id=two, q="booking") == []
    assert ids(issue_id=one, project_id="lab") == [c, a] and ids(issue_id=one, project_id="other") == []
    client.post(f"/jobs/{a}/cancel")
    assert ids(issue_id=one, state="cancelled") == [a] and ids(issue_id=two, state="cancelled") == []
    second = page(issue_id=one, size=1, page=2)
    assert [j["id"] for j in second["contents"]] == [a] and (second["total_length"], second["total_pages"]) == (2, 2)
    for unknown in (999, 0, -1, 2**63 - 1, 2**63, 10**30):
        r = client.get("/jobs", params={"issue_id": unknown})
        assert r.status_code == 200 and (r.json()["contents"], r.json()["total_length"]) == ([], 0), unknown


@pytest.mark.parametrize("value", ["x", "1.0", "1.5", "", "true", "2**63"])
def test_a_non_integer_issue_is_refused_like_a_bad_page(client, add, value):
    add()
    jobs, bad_page = client.get("/jobs", params={"issue_id": value}), client.get("/jobs", params={"page": value})
    assert jobs.status_code == 400 and jobs.json()["error"]["code"] == bad_page.json()["error"]["code"]


@pytest.mark.parametrize("query", [
    {"page": 0}, {"page": -1}, {"page": "x"}, {"page": "1.5"}, {"page": "1.0"}, {"page": ""}, {"size": 0},
    {"size": 101}, {"size": "ten"}, {"limit": 5},
])
def test_bad_pages_are_refused_like_the_issue_list(client, add, query):
    add()
    jobs, issues = client.get("/jobs", params=query), client.get("/issues", params=query)
    assert jobs.status_code == issues.status_code == 400 and jobs.json() == issues.json()


def test_search_finds_the_result(client, add, engine, github):
    job_id = add()
    engine.tick()
    github.open("claude/job-1-1", body="Used a unique index")
    engine.tick()
    assert [j["id"] for j in client.get("/jobs", params={"q": "unique INDEX"}).json()["contents"]] == [job_id]


@pytest.mark.parametrize("change, status", [
    ({"project_id": "none"}, 404), ({"depends": [99]}, 404), ({"criteria": []}, 400),
    ({"request": " "}, 400), ({"title": "a\nb"}, 400), ({"extra": 1}, 400),
])
def test_bad_jobs_are_refused(client, lab, change, status):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"], **change}
    assert client.post("/jobs", json=body).status_code == status
    assert client.get("/jobs").json()["contents"] == []


def test_cancel_and_retry_only_where_they_make_sense(client, add):
    job_id = add()
    post = lambda action: client.post(f"/jobs/{job_id}/{action}").status_code  # noqa: E731
    assert post("retry") == 409
    assert post("cancel") == 200 and post("cancel") == 409
    assert post("retry") == 200
    assert client.post("/jobs/99/cancel").status_code == 404


def _set_state(app, job_id, state):
    with app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))


@pytest.mark.parametrize("body, reason", [(None, ""), ({"reason": "nobody will retry it"}, "nobody will retry it")])
def test_a_failed_job_is_cancelled_and_can_be_retried(client, add, job, app, body, reason):
    job_id = add()
    _set_state(app, job_id, "failed")
    r = client.post(f"/jobs/{job_id}/cancel", json=body)
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["detail"]) == ("cancelled", reason)
    assert (job(job_id)["events"][-1]["action"], job(job_id)["events"][-1]["detail"]) == ("cancelled", reason)
    assert client.post(f"/jobs/{job_id}/retry").json()["state"] == "queued"


@pytest.mark.parametrize("state", ["running", "checking"])
def test_an_active_job_is_cancelled(client, add, app, state):
    job_id = add()
    _set_state(app, job_id, state)
    assert client.post(f"/jobs/{job_id}/cancel").json()["state"] == "cancelled"


@pytest.mark.parametrize("state", ["staged", "released", "cancelled"])
def test_cancel_refuses_other_states(client, add, job, app, state):
    job_id = add()
    _set_state(app, job_id, state)
    events = job(job_id)["events"]
    r = client.post(f"/jobs/{job_id}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "WRONG_STATE"
    assert job(job_id)["state"] == state and job(job_id)["events"] == events


@pytest.mark.parametrize("change, status", [
    ({}, 409), ({"id": "other", "repo": "ME/lab"}, 409), ({"id": "o", "repo": "a/b", "checks": []}, 400),
    ({"id": "o", "repo": "a/b", "main_branch": "staging"}, 400), ({"id": "o", "repo": "a/b/../c"}, 400),
    ({"id": "o", "repo": "a/b", "description": None}, 400), ({"id": "o", "repo": "a/b", "description": "x" * 501}, 400),
])
def test_bad_projects_are_refused(client, lab, change, status):
    body = {"id": "lab", "name": "Lab", "repo": "me/lab", "routine_id": "trig_1", **change}
    assert client.post("/projects", json=body).status_code == status


def test_update_project(client, lab):
    r = client.patch("/projects/lab", json={"routine_id": "trig_2", "checks": ["a", "b"]})
    assert r.json() == {**lab, "routine_id": "trig_2", "checks": ["a", "b"]}
    assert client.patch("/projects/lab", json={"name": None}).status_code == 400
    assert client.patch("/projects/nope", json={}).status_code == 404


def test_project_description(client, lab):
    assert lab["description"] == ""
    text = "Line one\n\n  Line two  \n"
    body = {"id": "o", "name": "O", "repo": "a/b", "routine_id": "trig_1", "description": text}
    assert client.post("/projects", json=body).json()["description"] == text
    assert [p["description"] for p in client.get("/projects").json()] == ["", text]
    for value in ["Set", "x" * 500, ""]:
        r = client.patch("/projects/lab", json={"description": value})
        assert r.status_code == 200 and r.json() == {**lab, "description": value}
    assert client.patch("/projects/lab", json={"name": "Lab 2"}).json()["description"] == ""


@pytest.mark.parametrize("value", [None, "x" * 501])
def test_a_bad_project_description_is_refused(client, lab, value):
    r = client.patch("/projects/lab", json={"description": value})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_REQUEST"
    assert client.get("/projects").json() == [lab]
