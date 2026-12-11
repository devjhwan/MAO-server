import pytest


def test_search(client, add):
    a, b = add("Booking page", request="예약 화면"), add("Login")
    ids = lambda **q: [j["id"] for j in client.get("/jobs", params=q).json()]  # noqa: E731
    assert ids() == [b, a]
    assert ids(q="예약") == [a] and ids(q="booking") == [a] and ids(q="%") == []
    client.post(f"/jobs/{b}/cancel")
    assert ids(state="cancelled") == [b] and ids(project_id="other") == [] and ids(limit=1) == [b]


def test_search_finds_the_result(client, add, engine, github):
    job_id = add()
    engine.tick()
    github.open("claude/job-1-1", body="Used a unique index")
    engine.tick()
    assert [j["id"] for j in client.get("/jobs", params={"q": "unique INDEX"}).json()] == [job_id]


@pytest.mark.parametrize("change, status", [
    ({"project_id": "none"}, 404), ({"depends": [99]}, 404), ({"criteria": []}, 400),
    ({"request": " "}, 400), ({"title": "a\nb"}, 400), ({"extra": 1}, 400),
])
def test_bad_jobs_are_refused(client, lab, change, status):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"], **change}
    assert client.post("/jobs", json=body).status_code == status
    assert client.get("/jobs").json() == []


def test_cancel_and_retry_only_where_they_make_sense(client, add):
    job_id = add()
    post = lambda action: client.post(f"/jobs/{job_id}/{action}").status_code  # noqa: E731
    assert post("retry") == 409
    assert post("cancel") == 200 and post("cancel") == 409
    assert post("retry") == 200
    assert client.post("/jobs/99/cancel").status_code == 404


@pytest.mark.parametrize("change, status", [
    ({}, 409), ({"id": "other", "repo": "ME/lab"}, 409), ({"id": "o", "repo": "a/b", "checks": []}, 400),
    ({"id": "o", "repo": "a/b", "main_branch": "staging"}, 400), ({"id": "o", "repo": "a/b/../c"}, 400),
])
def test_bad_projects_are_refused(client, lab, change, status):
    body = {"id": "lab", "name": "Lab", "repo": "me/lab", "routine_id": "trig_1", **change}
    assert client.post("/projects", json=body).status_code == status


def test_update_project(client, lab):
    r = client.patch("/projects/lab", json={"routine_id": "trig_2", "checks": ["a", "b"]})
    assert r.json() == {**lab, "routine_id": "trig_2", "checks": ["a", "b"]}
    assert client.patch("/projects/lab", json={"name": None}).status_code == 400
    assert client.patch("/projects/nope", json={}).status_code == 404
