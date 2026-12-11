"""Revisions: a new job that changes one already on staging."""

import pytest

from board.jobs.service import MAX_SUMMARY

CHANGE = {"change": "Round to two places instead of returning the full float", "criteria": ["divide(1, 3) == 0.33"]}


@pytest.fixture
def staged(add, engine, job, github):
    """staged(body) runs a job to staging, its PR saying `body`, and returns its id."""
    def run(body="Added divide with a test."):
        job_id = add(request="Please add divide", criteria=["divide(4, 2) == 2"])
        engine.tick()
        pr = github.open(job(job_id)["runs"][-1]["branch"], body=body)
        github.checks[pr["head"]["sha"]] = "success"
        engine.tick()
        assert job(job_id)["state"] == "staged"
        return job_id
    return run


def test_a_revision_carries_the_original(client, staged, engine, job, routines):
    original = staged()
    r = client.post(f"/jobs/{original}/revise", json=CHANGE)
    assert r.status_code == 201, r.text
    new = r.json()
    assert (new["revises"], new["state"], new["light"]) == (original, "queued", False)
    assert new["title"] == f"Revise job {original}: Add divide" and new["criteria"] == CHANGE["criteria"]
    assert job(original)["revised_by"] == [new["id"]]
    assert job(new["id"])["events"][0]["detail"] == f"revises job {original}"

    engine.tick()
    text = routines.fired[-1][2]
    for part in (CHANGE["change"], "Please add divide", "1. divide(4, 2) == 2", "#### Its pull request #1",
                 "Added divide with a test.", "already on `staging`", "divide(1, 3) == 0.33"):
        assert part in text
    assert text.index(CHANGE["change"]) < text.index("Please add divide"), "the change comes first"


def test_title_and_light_can_be_given(client, staged):
    new = client.post(f"/jobs/{staged()}/revise", json={**CHANGE, "title": "Round divide", "light": True}).json()
    assert (new["title"], new["light"]) == ("Round divide", True)


def test_a_long_pull_request_body_is_cut(client, staged):
    new = client.post(f"/jobs/{staged('x' * (MAX_SUMMARY + 50))}/revise", json=CHANGE).json()
    assert "x" * MAX_SUMMARY + " [...]" in new["request"] and "x" * (MAX_SUMMARY + 1) not in new["request"]


def test_a_revision_may_be_longer_than_a_typed_request(client, staged):
    original = staged("x" * MAX_SUMMARY)
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET request = ? WHERE id = ?", ("y" * 7900, original))
    r = client.post(f"/jobs/{original}/revise", json=CHANGE)
    assert r.status_code == 201 and len(r.json()["request"]) > 12000


def test_only_work_on_staging_is_revised(client, add):
    job_id = add()
    r = client.post(f"/jobs/{job_id}/revise", json=CHANGE)
    assert r.status_code == 409 and "queued" in r.text
    assert client.post("/jobs/99/revise", json=CHANGE).status_code == 404
    assert [j["id"] for j in client.get("/jobs").json()["contents"]] == [job_id]


@pytest.mark.parametrize("change", [{"criteria": []}, {"change": " "}, {"title": "a\nb"}, {"depends": [1]}])
def test_bad_revisions_are_refused(client, staged, change):
    assert client.post(f"/jobs/{staged()}/revise", json={**CHANGE, **change}).status_code == 400
