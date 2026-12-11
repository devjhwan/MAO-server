"""A QA session checks a result before it reaches staging."""

import re

import pytest

from board.flow.routines import StartRefused, StartUnknown

A, B, C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture
def qa(add, engine, github, routines, job):
    """A job whose green PR a QA session is checking."""
    class QA:
        id = add(light=False)

        def __init__(self):
            engine.tick()
            self.pr = github.open("claude/job-1-1", sha=A)
            for sha in (A, B, C):
                github.checks[sha] = "success"
            engine.tick()

        @property
        def key(self):
            return re.findall(r"MAO-QA (\w+) HELD", routines.fired[-1][2])[0]

        def say(self, verdict, sha, key=None):
            github.said.append(f"MAO-QA {key or self.key} {verdict} {sha}\n\nWhat I tried")
            engine.tick()

        def push(self, sha):
            self.pr["head"]["sha"] = sha
            engine.tick()

        @property
        def state(self):
            j = job(self.id)
            return j["state"], j["detail"]
    return QA()


WAITING = ("checking", "a QA session is checking it")


def test_not_merged_before_the_verdict(qa, engine, github, routines, job):
    engine.tick()
    assert qa.state == WAITING and not github.calls
    assert len(routines.fired) == 2, "one session to implement, one for QA"
    text = routines.fired[1][2]
    assert "Please add it" in text and "it works" in text and A in text and "#1" in text
    assert qa.key not in str(job(qa.id)), "the key stays secret"


def test_merged_when_it_held(qa, github, job):
    qa.say("HELD", A)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, A)]
    assert [(r["kind"], "What I tried" in r["summary"]) for r in job(qa.id)["runs"]] == [("implement", False), ("qa", True)]


@pytest.mark.parametrize("comment", [
    f"MAO-QA wrong HELD {A}", "MAO-QA KEY HELD", f"Looks fine. MAO-QA KEY HELD {A}", f"MAO-QA KEY held {A}",
])
def test_other_comments_do_not_count(qa, engine, github, comment):
    github.said.append(comment.replace("KEY", qa.key))
    engine.tick()
    assert qa.state == WAITING and not github.calls


def test_broken_is_merged_once_its_tests_pass(qa, github, routines):
    github.checks[B] = "failure"
    github.diffs = {(A, B): ("ahead", [("added", "test_zero.py")]), (B, C): ("ahead", [("modified", "calc.py")])}
    qa.push(B)
    qa.say("BROKEN", B)
    assert qa.state == ("checking", "test: failure") and not github.calls
    qa.push(C)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, C)] and len(routines.fired) == 2


@pytest.mark.parametrize("diffs, why", [
    ({(A, B): ("ahead", [("modified", "calc.py")])}, "changed existing files"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("ahead", [("modified", "t.py")])}, "were changed: t.py"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("ahead", [("removed", "t.py")])}, "were changed: t.py"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("diverged", [])}, "missing from the branch"),
    ({}, "added no tests"),
    ({(A, B): ("diverged", [])}, "missing from the branch"),
])
def test_tampering_needs_a_person(qa, github, clock, engine, diffs, why):
    github.diffs = diffs
    qa.push(C)
    qa.say("BROKEN", B)
    assert qa.state[0] == "checking" and "needs a person" in qa.state[1] and why in qa.state[1]
    assert not github.calls


def test_renaming_the_tests_away_needs_a_person(qa, github):
    github.compare = lambda repo, base, head: {"status": "ahead", "files": [
        {"status": "added", "filename": "t.py"} if base == A else
        {"status": "renamed", "filename": "x.txt", "previous_filename": "t.py"}]}
    qa.push(C)
    qa.say("BROKEN", B)
    assert "were changed: t.py" in qa.state[1] and not github.calls


def test_what_changed_after_the_qa_is_checked_again(qa, github, routines):
    qa.push(B)
    qa.say("HELD", A)
    assert qa.state == WAITING and len(routines.fired) == 3 and not github.calls
    qa.say("HELD", B)
    assert github.calls == [("merge", 1, B)]


def test_qa_does_not_go_on_forever(qa, github, routines):
    for old, new in ((A, B), (B, C), (C, A)):
        qa.push(new)
        qa.say("HELD", old)
    assert "kept changing" in qa.state[1] and len(routines.fired) == 4 and not github.calls


def test_a_verdict_on_another_commit_does_not_count(qa, github):
    qa.say("HELD", B)
    assert qa.state[0] == "checking" and not github.calls


def test_silence_needs_a_person(add, engine, github, job, clock):
    job_id = add(light=False)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()
    clock.advance(minutes=59)
    engine.tick()
    assert job(job_id)["detail"] == WAITING[1]
    clock.advance(hours=9)
    engine.tick()
    assert job(job_id)["state"] == "checking" and "gave no verdict" in job(job_id)["detail"] and not github.calls


@pytest.mark.parametrize("error, sessions, detail", [
    (StartRefused("busy"), 4, "could not start the QA session: busy"),
    (StartUnknown("lost"), 2, WAITING[1]),
])
def test_start_trouble(add, engine, github, job, routines, error, sessions, detail):
    job_id = add(light=False)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    routines.error = error
    for _ in range(3):
        engine.tick()
    assert len(routines.fired) == sessions and job(job_id)["detail"] == detail and not github.calls


def test_retry_gets_a_fresh_qa(qa, engine, github, client, routines):
    qa.pr["state"] = "closed"
    engine.tick()
    client.post(f"/jobs/{qa.id}/retry")
    engine.tick()
    branch = re.findall(r"claude/job-1-\d+", routines.fired[-1][2])[0]
    github.said.append(f"MAO-QA {re.findall(r'MAO-QA (.+?) HELD', routines.fired[1][2])[0]} BROKEN {B}")
    github.open(branch, sha=B)
    engine.tick()
    assert qa.state == WAITING and len(routines.fired) == 4 and not github.calls


def test_small_edits_skip_qa(add, engine, github, job, routines):
    job_id = add(light=True)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()
    assert job(job_id)["state"] == "staged" and len(routines.fired) == 1


def test_jobs_get_qa_unless_said_otherwise(client, lab):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"]}
    assert client.post("/jobs", json=body).json()["light"] is False


def test_held_with_tests_is_merged_at_the_tests_commit(qa, github, routines, job):
    github.diffs = {(A, B): ("ahead", [("added", "test_regression.py")])}
    qa.push(B)
    qa.say("HELD", B)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, B)] and len(routines.fired) == 2
    assert job(qa.id)["runs"][-1]["kind"] == "qa"


def test_held_with_tests_waits_for_the_checks_on_them(qa, github):
    github.diffs = {(A, B): ("ahead", [("added", "test_regression.py")])}
    github.checks[B] = "pending"
    qa.push(B)
    qa.say("HELD", B)
    assert qa.state == ("checking", "test: pending") and not github.calls
    github.checks[B] = "success"
    qa.push(B)
    assert github.calls == [("merge", 1, B)]


@pytest.mark.parametrize("diffs, why", [
    ({(A, B): ("ahead", [("added", "t.py"), ("modified", "calc.py")])}, "changed existing files"),
    ({}, "added no tests"),
    ({(A, B): ("diverged", [])}, "missing from the branch"),
])
def test_held_with_tests_that_touch_more_needs_a_person(qa, github, diffs, why):
    github.diffs = diffs
    qa.push(B)
    qa.say("HELD", B)
    assert qa.state[0] == "checking" and "needs a person" in qa.state[1] and why in qa.state[1]
    assert not github.calls


def test_held_with_tests_is_checked_again_when_the_head_moved_on(qa, github, routines):
    github.diffs = {(A, B): ("ahead", [("added", "test_regression.py")])}
    qa.push(C)
    qa.say("HELD", B)
    assert qa.state == WAITING and len(routines.fired) == 3 and not github.calls
    qa.say("HELD", C)
    assert github.calls == [("merge", 1, C)]


def test_the_session_is_told_how_to_work(qa, routines):
    text = routines.fired[1][2]
    assert "full test suite" in text and "regression" in text and "integration" in text and "security" in text
    assert f"MAO-QA {qa.key} HELD <commit id>" in text and f"MAO-QA {qa.key} HELD {A}" in text
    assert "unit tests only" in routines.fired[0][2] and "QA session" in routines.fired[0][2]
