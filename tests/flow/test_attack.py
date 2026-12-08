"""Another session tries to break a result before it reaches staging."""

import re

import pytest

from board.flow.routines import StartRefused, StartUnknown

A, B, C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture
def attack(add, engine, github, routines, job):
    """A job whose green PR is being attacked."""
    class Attack:
        id = add(light=False)

        def __init__(self):
            engine.tick()
            self.pr = github.open("claude/job-1-1", sha=A)
            for sha in (A, B, C):
                github.checks[sha] = "success"
            engine.tick()

        @property
        def key(self):
            return re.findall(r"MAO-BREAK (\w+) HELD", routines.fired[-1][2])[0]

        def say(self, verdict, sha, key=None):
            github.said.append(f"MAO-BREAK {key or self.key} {verdict} {sha}\n\nWhat I tried")
            engine.tick()

        def push(self, sha):
            self.pr["head"]["sha"] = sha
            engine.tick()

        @property
        def state(self):
            j = job(self.id)
            return j["state"], j["detail"]
    return Attack()


WAITING = ("checking", "another session is trying to break it")


def test_not_merged_before_the_verdict(attack, engine, github, routines, job):
    engine.tick()
    assert attack.state == WAITING and not github.calls
    assert len(routines.fired) == 2, "one session to implement, one to attack"
    text = routines.fired[1][2]
    assert "Please add it" in text and "it works" in text and A in text and "#1" in text
    assert attack.key not in str(job(attack.id)), "the key stays secret"


def test_merged_when_it_held(attack, github, job):
    attack.say("HELD", A)
    assert attack.state[0] == "staged" and github.calls == [("merge", 1, A)]
    assert [(r["kind"], "What I tried" in r["summary"]) for r in job(attack.id)["runs"]] == [("implement", False), ("break", True)]


@pytest.mark.parametrize("comment", [
    f"MAO-BREAK wrong HELD {A}", "MAO-BREAK KEY HELD", f"Looks fine. MAO-BREAK KEY HELD {A}", f"MAO-BREAK KEY held {A}",
])
def test_other_comments_do_not_count(attack, engine, github, comment):
    github.said.append(comment.replace("KEY", attack.key))
    engine.tick()
    assert attack.state == WAITING and not github.calls


def test_broken_is_merged_once_its_tests_pass(attack, github, routines):
    github.checks[B] = "failure"
    github.diffs = {(A, B): ("ahead", [("added", "test_zero.py")]), (B, C): ("ahead", [("modified", "calc.py")])}
    attack.push(B)
    attack.say("BROKEN", B)
    assert attack.state == ("checking", "test: failure") and not github.calls
    attack.push(C)
    assert attack.state[0] == "staged" and github.calls == [("merge", 1, C)] and len(routines.fired) == 2


@pytest.mark.parametrize("diffs, why", [
    ({(A, B): ("ahead", [("modified", "calc.py")])}, "changed existing files"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("ahead", [("modified", "t.py")])}, "were changed: t.py"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("ahead", [("removed", "t.py")])}, "were changed: t.py"),
    ({(A, B): ("ahead", [("added", "t.py")]), (B, C): ("diverged", [])}, "missing from the branch"),
    ({}, "added no tests"),
    ({(A, B): ("diverged", [])}, "missing from the branch"),
])
def test_tampering_needs_a_person(attack, github, clock, engine, diffs, why):
    github.diffs = diffs
    attack.push(C)
    attack.say("BROKEN", B)
    assert attack.state[0] == "checking" and "needs a person" in attack.state[1] and why in attack.state[1]
    assert not github.calls


def test_renaming_the_tests_away_needs_a_person(attack, github):
    github.compare = lambda repo, base, head: {"status": "ahead", "files": [
        {"status": "added", "filename": "t.py"} if base == A else
        {"status": "renamed", "filename": "x.txt", "previous_filename": "t.py"}]}
    attack.push(C)
    attack.say("BROKEN", B)
    assert "were changed: t.py" in attack.state[1] and not github.calls


def test_what_changed_after_the_attack_is_attacked_again(attack, github, routines):
    attack.push(B)
    attack.say("HELD", A)
    assert attack.state == WAITING and len(routines.fired) == 3 and not github.calls
    attack.say("HELD", B)
    assert github.calls == [("merge", 1, B)]


def test_attacks_do_not_go_on_forever(attack, github, routines):
    for old, new in ((A, B), (B, C), (C, A)):
        attack.push(new)
        attack.say("HELD", old)
    assert "kept changing" in attack.state[1] and len(routines.fired) == 4 and not github.calls


def test_a_verdict_on_another_commit_does_not_count(attack, github):
    attack.say("HELD", B)
    assert attack.state[0] == "checking" and not github.calls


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
    (StartRefused("busy"), 4, "could not start the attack: busy"),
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


def test_retry_is_attacked_afresh(attack, engine, github, client, routines):
    attack.pr["state"] = "closed"
    engine.tick()
    client.post(f"/jobs/{attack.id}/retry")
    engine.tick()
    branch = re.findall(r"claude/job-1-\d+", routines.fired[-1][2])[0]
    github.said.append(f"MAO-BREAK {re.findall(r'MAO-BREAK (.+?) HELD', routines.fired[1][2])[0]} BROKEN {B}")
    github.open(branch, sha=B)
    engine.tick()
    assert attack.state == WAITING and len(routines.fired) == 4 and not github.calls


def test_small_edits_are_not_attacked(add, engine, github, job, routines):
    job_id = add(light=True)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()
    assert job(job_id)["state"] == "staged" and len(routines.fired) == 1


def test_jobs_are_attacked_unless_said_otherwise(client, lab):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"]}
    assert client.post("/jobs", json=body).json()["light"] is False
