"""Measurement records and the results table."""

import json
import re

import pytest

from board.flow.routines import StartRefused

A, B, C, T = "a" * 40, "b" * 40, "c" * 40, "d" * 40
DIVIDE, ZERO, LATER = "tests/test_calc.py::test_divide", "tests/test_calc.py::test_zero[0]", "test_later"
USAGE = {"input_tokens": 10, "output_tokens": 2000, "cache_write_tokens": 300, "cache_read_tokens": 40000,
         "cost_usd": 0.25}


@pytest.fixture
def broken_then_fixed(add, engine, github, routines, clock):
    """A job whose QA tests DIVIDE and ZERO failed on A, LATER failed on the fix B, passed at C and merged."""
    job_id = add(light=False)
    clock.advance(minutes=4)
    engine.tick()
    clock.advance(minutes=10)
    pr = github.open("claude/job-1-1", sha=A)
    github.checks.update({A: "success", B: "success", C: "success"})
    engine.tick()
    key = re.findall(r"MAO-QA (\w+) DONE", routines.fired[-1][2])[0]
    clock.advance(minutes=20)
    github.said.append(f"MAO-QA {key} DONE {A}\n\nDividing by zero returns 0")
    engine.tick()
    github.finish(A, passed=False, failures=[{"test": DIVIDE, "message": "1/0"}, {"test": ZERO, "message": "0"}])
    engine.tick()
    pr["head"]["sha"] = B
    engine.tick()
    github.finish(B, passed=False, failures=[{"test": LATER, "message": "x"}])
    engine.tick()
    clock.advance(minutes=6)
    pr["head"]["sha"] = C
    engine.tick()
    github.finish(C)
    engine.tick()
    return job_id


def note(client, job_id, run_id, test, label="real"):
    return client.post(f"/jobs/{job_id}/notes",
                       json={"kind": "verdict", "label": label, "text": "why", "run_id": run_id, "test": test})


def results(client):
    r = client.get("/projects/lab/results")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_measured_job(client, broken_then_fixed, job):
    implement, qa = [r["id"] for r in job(broken_then_fixed)["runs"]]
    assert client.put(f"/runs/{implement}/usage", json=USAGE).status_code == 200
    assert client.put(f"/runs/{qa}/usage", json={**USAGE, "cost_usd": 0.05}).status_code == 200
    assert note(client, broken_then_fixed, qa, DIVIDE).status_code == 201
    for code, sha, passed in (("before", A, 7), ("final", C, 9)):
        grade = {"code": code, "commit_sha": sha, "tests_commit": T, "passed": passed, "failed": 10 - passed}
        assert client.post(f"/jobs/{broken_then_fixed}/grades", json=grade).status_code == 201

    row, = results(client)
    assert row["state"] == "staged" and row["alone"] is True
    assert row["minutes"] == {"waiting": 4.0, "working": 36.0, "attacking": 26.0, "total": 40.0}
    assert row["commits"] == {"before": A, "final": C}
    assert row["attacks"] == [{"run_id": qa, "verdict": "BROKEN",
                               "found": [{"test": DIVIDE, "class": "real"}, {"test": ZERO, "class": None}],
                               "counts": {"real": 1, "minor": 0, "wrong": 0, "unclassified": 1}}]
    assert row["usage"]["implement"] == {**USAGE, "sessions": 1, "unmeasured": 0}
    assert row["usage"]["qa"]["cost_usd"] == 0.05 and row["usage"]["break"]["sessions"] == 0
    assert {k: (g["passed"], g["rate"]) for k, g in row["grades"].items()} == {"before": (7, 0.7), "final": (9, 0.9)}
    assert all("key" not in r for r in job(broken_then_fixed)["runs"]), "the QA key stays secret"


def test_the_latest_note_of_a_test_counts_and_earlier_ones_remain(client, broken_then_fixed, job):
    qa = job(broken_then_fixed)["runs"][1]["id"]
    for test, label in ((DIVIDE, "real"), (ZERO, "minor"), (DIVIDE, "wrong")):
        assert note(client, broken_then_fixed, qa, test, label).status_code == 201

    row, = results(client)
    assert row["attacks"][0]["found"] == [{"test": DIVIDE, "class": "wrong"}, {"test": ZERO, "class": "minor"}]
    assert row["attacks"][0]["counts"] == {"real": 0, "minor": 1, "wrong": 1, "unclassified": 0}
    assert [(n["test"], n["label"]) for n in row["notes"]] == [(DIVIDE, "real"), (ZERO, "minor"), (DIVIDE, "wrong")]


@pytest.fixture
def qa_run(add, engine, github, routines):
    """A job whose QA session said it was done on A; qa.yml has not ended yet. Returns (job id, run id)."""
    job_id = add(light=False)
    engine.tick()
    github.open("claude/job-1-1", sha=A)
    github.checks[A] = "success"
    engine.tick()
    key = re.findall(r"MAO-QA (\w+) DONE", routines.fired[-1][2])[0]
    github.said.append(f"MAO-QA {key} DONE {A}")
    engine.tick()
    return job_id, 2


def test_a_qa_run_without_a_result_yet(client, qa_run):
    job_id, run_id = qa_run
    assert note(client, job_id, run_id, DIVIDE).json()["error"]["code"] == "TEST_NOT_FAILED"
    row, = results(client)
    assert row["attacks"] == [{"run_id": run_id, "verdict": None, "found": [],
                               "counts": {"real": 0, "minor": 0, "wrong": 0, "unclassified": 0}}]


def test_a_qa_run_that_held(client, qa_run, github, engine):
    job_id, run_id = qa_run
    github.finish(A)
    engine.tick()
    assert note(client, job_id, run_id, DIVIDE).json()["error"]["code"] == "TEST_NOT_FAILED"
    row, = results(client)
    assert row["attacks"][0]["verdict"] == "HELD" and row["attacks"][0]["found"] == []


def check_ended_in_error(app, run_id, result=None):
    """The run's check ended in an error; with a result, a person re-ran it on the same commit and it ended so."""
    with app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE qa_checks SET error = 'no run found' WHERE run_id = ?", (run_id,))
        if result is not None:
            conn.execute("INSERT INTO qa_checks (run_id, sha, ref, started_at, passed, result)"
                         " VALUES (?, ?, 'main', '2026-01-01T00:00:00Z', 0, ?)", (run_id, A, json.dumps(result)))


def test_checks_that_ended_in_an_error_are_skipped(app, client, qa_run):
    job_id, run_id = qa_run
    check_ended_in_error(app, run_id, {"project": "lab", "sha": A, "passed": False,
                                       "failures": [{"test": ZERO, "message": "0"}]})
    assert note(client, job_id, run_id, ZERO).status_code == 201
    row, = results(client)
    assert row["attacks"] == [{"run_id": run_id, "verdict": "BROKEN", "found": [{"test": ZERO, "class": "real"}],
                               "counts": {"real": 1, "minor": 0, "wrong": 0, "unclassified": 0}}]


def test_a_qa_run_whose_checks_all_ended_in_an_error(app, client, qa_run):
    job_id, run_id = qa_run
    check_ended_in_error(app, run_id)
    assert note(client, job_id, run_id, DIVIDE).json()["error"]["code"] == "TEST_NOT_FAILED"
    row, = results(client)
    assert row["attacks"][0]["verdict"] is None and row["attacks"][0]["found"] == []


def test_a_failed_test_is_named_exactly_at_any_length(app, client, qa_run):
    job_id, run_id = qa_run
    long_test = "test_long[" + "x" * 5000 + "]"
    check_ended_in_error(app, run_id, {"project": "lab", "sha": A, "passed": False, "failures": [{"test": long_test}]})
    assert note(client, job_id, run_id, f" {long_test}").json()["error"]["code"] == "TEST_NOT_FAILED"
    assert note(client, job_id, run_id, long_test).status_code == 201
    assert results(client)[0]["attacks"][0]["found"] == [{"test": long_test, "class": "real"}]


@pytest.mark.parametrize("test, code", [(None, "TEST_NEEDED"), (LATER, "TEST_NOT_FAILED"), ("nope", "TEST_NOT_FAILED")])
def test_verdict_notes_on_a_qa_run_name_a_test_of_its_first_check(client, broken_then_fixed, job, test, code):
    qa = job(broken_then_fixed)["runs"][1]["id"]
    r = note(client, broken_then_fixed, qa, test)
    assert r.status_code == 400 and r.json()["error"]["code"] == code
    assert results(client)[0]["notes"] == []


def test_runs_of_kind_break_are_still_measured(app, client, add, engine):
    """Runs from before the QA session was named so keep kind break and their MAO-BREAK verdict."""
    job_id = add(light=False)
    engine.tick()
    with app.state.db.transaction(write=True) as conn:
        run_id = conn.execute(
            "INSERT INTO runs (job_id, kind, key, head_sha, summary, started_at, cost_usd, input_tokens, output_tokens,"
            " cache_write_tokens, cache_read_tokens) VALUES (?, 'break', 'k', ?, ?, '2026-01-01T00:00:00Z', 0.5, 1, 1, 1, 1)",
            (job_id, A, f"MAO-BREAK k HELD {A}\n\nWhat I tried")).lastrowid
    held = {"kind": "verdict", "label": "wrong", "text": "it held", "run_id": run_id}
    assert client.post(f"/jobs/{job_id}/notes", json=held).status_code == 201

    assert note(client, job_id, run_id, DIVIDE).json()["error"]["code"] == "TEST_ON_BREAK"
    assert client.post(f"/jobs/{job_id}/notes", json={**held, "label": "real"}).status_code == 201

    row, = results(client)
    assert row["attacks"] == [{"run_id": run_id, "verdict": "HELD", "class": "wrong"}]
    assert [n["test"] for n in row["notes"]] == [None, None]
    assert row["usage"]["break"]["cost_usd"] == 0.5 and row["usage"]["qa"]["sessions"] == 0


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
    assert row["interventions"] == {"retried": 1, "qa_retried": 0, "qa_judged": 0, "cancelled": 1, "merged_by_person": 1, "noted": 1}
    assert [e["detail"] for e in job(job_id)["events"] if e["action"] == "cancelled"] == ["wrong project"]
    assert row["usage"]["implement"] == {k: 0 for k in USAGE} | {"sessions": 1, "unmeasured": 1}


def test_cancelling_a_failed_job_is_not_counted_as_stopping_work(client, add, engine, routines):
    routines.error = StartRefused("routine API answered 401: bad token")
    failed = add()
    engine.tick()
    routines.error = None
    assert client.post(f"/jobs/{failed}/cancel", json={"reason": "nobody will retry it"}).status_code == 200
    stopped = add("Add multiply")
    engine.tick()
    assert client.post(f"/jobs/{stopped}/cancel").status_code == 200

    rows = {r["id"]: r for r in results(client)}
    assert (rows[failed]["interventions"]["cancelled"], rows[failed]["failed"]) == (0, 1)
    assert (rows[stopped]["interventions"]["cancelled"], rows[stopped]["failed"]) == (1, 0)


def test_automatic_retries_and_resumes_are_counted_apart(client, add, engine, github, routines, clock, job):
    routines.error = StartRefused("routine API answered 429", retry=True)
    job_id = add()
    engine.tick()
    for _ in range(2):
        clock.advance(minutes=10)
        engine.tick()
    routines.error = None
    clock.advance(minutes=10)
    engine.tick()
    client.post(f"/jobs/{job_id}/resumed", json={"reason": "usage limit"})
    github.open(job(job_id)["runs"][-1]["branch"], sha=A)
    github.checks[A] = "success"
    engine.tick()

    row, = results(client)
    assert row["state"] == "staged" and row["alone"] is True
    assert row["automatic"] == {"start_retried": 3, "resumed": 1}
    assert row["interventions"] == {"retried": 0, "qa_retried": 0, "qa_judged": 0, "cancelled": 0, "merged_by_person": 0, "noted": 0}
    assert row["minutes"]["waiting"] == 30.0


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
    ({"kind": "bug", "label": "person", "text": "x", "test": "t"}, "NO_TEST"),
])
def test_bad_notes_are_refused(client, add, engine, note, code):
    add()
    engine.tick()  # run 1: its implement session
    r = client.post("/jobs/1/notes", json=note)
    assert r.status_code == 400 and r.json()["error"]["code"] == code


def test_records_name_what_exists(client, lab):
    grade = {"code": "final", "commit_sha": A, "tests_commit": T, "passed": 1, "failed": 0}
    assert client.post("/jobs/9/grades", json=grade).status_code == 404
    assert client.put("/runs/9/usage", json=USAGE).status_code == 404
    assert client.get("/projects/nope/results").status_code == 404
    assert client.post("/jobs/9/grades", json={**grade, "commit_sha": "abc"}).status_code == 400
