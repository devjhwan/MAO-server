"""Measurement records and the results table (docs/metrics.md)."""

import re

import pytest

A, B, C, T = "a" * 40, "b" * 40, "c" * 40, "d" * 40
USAGE = {"input_tokens": 10, "output_tokens": 2000, "cache_write_tokens": 300, "cache_read_tokens": 40000,
         "cost_usd": 0.25}


@pytest.fixture
def broken_then_fixed(add, engine, github, routines, clock):
    """A job that was attacked at A, found BROKEN with tests B, fixed at C and merged. Returns its id."""
    job_id = add(light=False)
    clock.advance(minutes=4)
    engine.tick()
    clock.advance(minutes=10)
    pr = github.open("claude/job-1-1", sha=A)
    github.checks.update({A: "success", B: "failure", C: "success"})
    github.diffs = {(A, B): ("ahead", [("added", "test_zero.py")]), (B, C): ("ahead", [("modified", "calc.py")])}
    engine.tick()
    key = re.findall(r"MAO-BREAK (\w+) HELD", routines.fired[-1][2])[0]
    clock.advance(minutes=20)
    pr["head"]["sha"] = B
    github.said.append(f"MAO-BREAK {key} BROKEN {B}\n\nDividing by zero returns 0")
    engine.tick()
    clock.advance(minutes=6)
    pr["head"]["sha"] = C
    engine.tick()
    return job_id


def results(client):
    r = client.get("/projects/lab/results")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_measured_job(client, broken_then_fixed, job):
    implement, attack = [r["id"] for r in job(broken_then_fixed)["runs"]]
    assert client.put(f"/runs/{implement}/usage", json=USAGE).status_code == 200
    assert client.put(f"/runs/{attack}/usage", json={**USAGE, "cost_usd": 0.05}).status_code == 200
    note = {"kind": "verdict", "label": "real", "text": "zero must raise", "run_id": attack}
    assert client.post(f"/jobs/{broken_then_fixed}/notes", json=note).status_code == 201
    for code, sha, passed in (("before", A, 7), ("final", C, 9)):
        grade = {"code": code, "commit_sha": sha, "tests_commit": T, "passed": passed, "failed": 10 - passed}
        assert client.post(f"/jobs/{broken_then_fixed}/grades", json=grade).status_code == 201

    row, = results(client)
    assert row["state"] == "staged" and row["alone"] is True
    assert row["minutes"] == {"waiting": 4.0, "working": 36.0, "attacking": 26.0, "total": 40.0}
    assert row["commits"] == {"before": A, "final": C}
    assert row["attacks"] == [{"run_id": attack, "verdict": "BROKEN", "class": "real"}]
    assert row["usage"]["implement"] == {**USAGE, "sessions": 1, "unmeasured": 0}
    assert row["usage"]["break"]["cost_usd"] == 0.05
    assert {k: (g["passed"], g["rate"]) for k, g in row["grades"].items()} == {"before": (7, 0.7), "final": (9, 0.9)}
    assert all("key" not in r for r in job(broken_then_fixed)["runs"]), "the break key stays secret"


def test_interventions_are_counted(client, add, engine, github, job):
    job_id = add()
    client.post(f"/jobs/{job_id}/cancel", json={"reason": "wrong project"})
    client.post(f"/jobs/{job_id}/retry")
    engine.tick()
    github.open("claude/job-1-1", merged_at="now", state="closed")  # a person merged it
    engine.tick()
    client.post(f"/jobs/{job_id}/notes", json={"kind": "intervention", "label": "direct_fix", "text": "fixed a typo"})

    row, = results(client)
    assert row["state"] == "staged" and row["alone"] is False
    assert row["interventions"] == {"retried": 1, "cancelled": 1, "merged_by_person": 1, "noted": 1}
    assert [e["detail"] for e in job(job_id)["events"] if e["type"] == "cancelled"] == ["wrong project"]
    assert row["usage"]["implement"] == {k: 0 for k in USAGE} | {"sessions": 1, "unmeasured": 1}


def test_a_job_not_yet_done(client, add):
    add()
    row, = results(client)
    assert row["minutes"]["total"] is None and row["commits"] == {"before": None, "final": None}
    assert row["alone"] is False and row["grades"] == {} and row["attacks"] == []


@pytest.mark.parametrize("note, code", [
    ({"kind": "bug", "label": "real", "text": "x"}, "BAD_LABEL"),
    ({"kind": "verdict", "label": "real", "text": "x"}, "RUN_NEEDED"),
    ({"kind": "verdict", "label": "real", "text": "x", "run_id": 1}, "WRONG_RUN"),
    ({"kind": "bug", "label": "person", "text": "x", "run_id": 1}, "NO_RUN"),
])
def test_bad_notes_are_refused(client, add, engine, note, code):
    add()
    engine.tick()  # run 1: its implement session
    r = client.post("/jobs/1/notes", json=note)
    assert r.status_code == 422 and r.json()["error"]["code"] == code


def test_records_name_what_exists(client, lab):
    grade = {"code": "final", "commit_sha": A, "tests_commit": T, "passed": 1, "failed": 0}
    assert client.post("/jobs/9/grades", json=grade).status_code == 404
    assert client.put("/runs/9/usage", json=USAGE).status_code == 404
    assert client.get("/projects/nope/results").status_code == 404
    assert client.post("/jobs/9/grades", json={**grade, "commit_sha": "abc"}).status_code == 422
