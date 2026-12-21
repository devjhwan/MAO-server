"""A QA session writes tests to the QA repository; qa.yml runs them before a result reaches staging."""

import re

import httpx
import pytest

from board.core import config
from board.flow.qa import find_dispute
from board.flow.routines import StartRefused, StartUnknown

A, B, C = "a" * 40, "b" * 40, "c" * 40
WAITING = ("checking", "a QA session is checking it")
RUNNING = ("checking", "the QA tests are running")
FAILED = ("checking", "the QA tests failed: waiting for a fix")
DISPUTED = ("checking", "needs a person to merge: the implement session says a QA test is wrong")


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
            return re.findall(r"MAO-QA (\w+) DONE", routines.fired[-1][2])[0]

        def done(self, sha, key=None):
            github.said.append(f"MAO-QA {key or self.key} DONE {sha}\n\nWhat I tried")
            engine.tick()

        def push(self, sha):
            self.pr["head"]["sha"] = sha
            engine.tick()

        def finish(self, sha, passed=True, **result):
            github.finish(sha, passed, **result)
            engine.tick()

        @property
        def state(self):
            j = job(self.id)
            return j["state"], j["detail"]
    return QA()


def test_not_merged_before_the_session_is_done(qa, engine, github, routines, job):
    engine.tick()
    assert qa.state == WAITING and not github.calls and not github.dispatched
    assert len(routines.fired) == 2, "one session to implement, one for QA"
    text = routines.fired[1][2]
    assert "Please add it" in text and "it works" in text and A in text and "#1" in text
    assert qa.key not in str(job(qa.id)), "the key stays secret"


def test_the_session_is_told_how_to_work(qa, routines):
    text = routines.fired[1][2]
    assert "`me/qa`" in text and "access `push`" in text and "`qa/job-1`" in text and "`projects/lab/`" in text
    assert "regression" in text and "integration" in text and "security" in text and "README" in text
    assert "push nothing to `me/lab`" in text and "Run only the tests you wrote" in text
    assert f"MAO-QA {qa.key} DONE {A}" in text


def test_the_session_is_told_to_keep_off_the_database_and_external_services(qa, routines):
    text = " ".join(routines.fired[1][2].split())
    tests = text.split("## Tests", 1)[1].split("##", 1)[0]
    assert "Tests never read or write the project's database or data files directly" in tests
    assert "only through the project's running interface (HTTP API, pages, command line)" in tests
    assert "Do not build fake servers or other stand-ins for external services the project calls" in tests
    assert "left to the project's own unit tests; do not test it in QA" in tests


def test_the_session_is_told_to_write_playwright_specs(qa, routines):
    tests = " ".join(routines.fired[1][2].split()).split("## Tests", 1)[1].split("##", 1)[0]
    assert "New tests are TypeScript Playwright Test specs, written the way the README says" in tests
    assert "Add no new pytest tests; existing pytest tests may still be changed" in tests
    assert "create it in your branch the way the README describes adding a project" in tests
    assert "schema sweep" not in tests
    assert "For a change to a screen, test the affected screens in phone and desktop using the project's fixtures" in tests
    assert "add fixture states when the change needs them" in tests


def test_the_implement_session_is_told_where_qa_tests_live(qa, routines):
    text = routines.fired[0][2]
    assert "`me/qa`" in text and "`qa/job-1`" in text and "Never change the QA repository" in text
    assert "push failing tests to your branch" not in text


def test_the_implement_session_is_told_how_to_dispute_a_qa_test(qa, routines):
    text = " ".join(routines.fired[0][2].split())
    assert "first line exactly `MAO-QA-DISPUTE <commit>`" in text and "40-character head commit" in text
    assert "push nothing for that failure and keep watching" in text
    assert "Never post this line to avoid fixing your own code" in text


@pytest.mark.parametrize("comments, found", [
    ([f"MAO-QA-DISPUTE {A}\n\n`test_x` wants 2, the request says 1"], True),
    ([f"  MAO-QA-DISPUTE {A}  "], True),
    (["Thanks", f"MAO-QA-DISPUTE {A}"], True),
    ([f"MAO-QA-DISPUTE {B}"], False),
    ([f"MAO-QA-DISPUTE {A} test_x is wrong"], False),
    ([f"I disagree. MAO-QA-DISPUTE {A}"], False),
    ([f"Why\nMAO-QA-DISPUTE {A}"], False),
    ([f"MAO-QA-DISPUTE {A[:7]}"], False),
    ([f"mao-qa-dispute {A}"], False),
    ([], False),
])
def test_find_dispute(comments, found):
    assert find_dispute(comments, A) is found


def test_a_short_sha_is_never_disputed():
    assert not find_dispute(["MAO-QA-DISPUTE abc"], "abc")


def test_a_disputed_failure_needs_a_person_at_qa(qa, engine, github, job):
    qa.done(A)
    qa.finish(A, passed=False)
    github.said.append(f"MAO-QA-DISPUTE {A}\n\n`test_divide` contradicts the request")
    engine.tick()
    assert qa.state == DISPUTED and job(qa.id)["stage"] == "qa"
    assert not github.calls and len(github.dispatched) == 1


def test_a_dispute_already_there_when_qa_fails_counts(qa, engine, github):
    qa.done(A)
    github.said.append(f"MAO-QA-DISPUTE {A}")
    qa.finish(A, passed=False)
    assert qa.state == DISPUTED


def test_a_dispute_of_another_commit_is_ignored(qa, engine, github):
    qa.done(A)
    qa.finish(A, passed=False)
    github.said.append(f"MAO-QA-DISPUTE {B}")
    engine.tick()
    assert qa.state == FAILED


def test_a_dispute_of_a_passed_check_is_ignored(qa, github):
    github.said.append(f"MAO-QA-DISPUTE {A}")
    qa.done(A)
    qa.finish(A)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, A)]


def test_a_new_commit_after_a_dispute_runs_qa_again(qa, engine, github, routines):
    github.branches.add(("me/qa", "qa/job-1"))
    qa.done(A)
    qa.finish(A, passed=False)
    github.said.append(f"MAO-QA-DISPUTE {A}")
    engine.tick()
    assert qa.state == DISPUTED
    qa.push(B)
    assert qa.state == RUNNING and github.dispatched[-1] == ("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": B})
    qa.finish(B, passed=False)
    assert qa.state == FAILED, "the old dispute is not about the new head"
    qa.push(C)
    qa.finish(C)
    assert qa.state[0] == "staged" and len(routines.fired) == 2


def test_done_starts_qa_yml_on_main_without_a_qa_branch(qa, github, job):
    qa.done(A)
    assert github.dispatched == [("me/qa", "qa.yml", "main", {"project": "lab", "sha": A})]
    assert qa.state == RUNNING and not github.calls
    assert "What I tried" in job(qa.id)["runs"][-1]["summary"]


def test_done_starts_qa_yml_on_the_qa_branch(qa, github):
    github.branches.add(("me/qa", "qa/job-1"))
    qa.done(A)
    assert github.dispatched[0][2] == "qa/job-1"


def test_passed_merges_and_is_commented(qa, github):
    qa.done(A)
    qa.finish(A)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, A)]
    (repo, number, body), = github.commented
    assert (repo, number) == ("me/lab", 1) and "QA passed" in body and "https://github.com/run/1" in body


def test_failed_waits_for_a_fix_and_runs_the_same_tests_again(qa, github, routines):
    github.branches.add(("me/qa", "qa/job-1"))
    qa.done(A)
    qa.finish(A, passed=False)
    assert qa.state == FAILED and not github.calls
    body = github.commented[-1][2]
    assert "QA failed" in body and "https://github.com/run/1" in body and "`test_divide`: 1/0" in body

    github.checks[B] = "pending"
    qa.push(B)
    assert qa.state == ("checking", "test: pending") and len(github.dispatched) == 1, "checks first"
    github.checks[B] = "success"
    qa.push(B)
    assert github.dispatched[-1] == ("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": B})
    qa.finish(B, passed=False)
    assert qa.state == FAILED

    github.branches.clear()  # the same ref, even if it is gone meanwhile
    qa.push(C)
    assert github.dispatched[-1][2] == "qa/job-1"
    qa.finish(C)
    assert qa.state[0] == "staged" and github.calls == [("merge", 1, C)]
    assert len(routines.fired) == 2, "no new QA session for fixes"
    assert len(github.commented) == 3


def test_a_setup_error_is_commented(qa, github):
    qa.done(A)
    qa.finish(A, passed=False, failures=[], setup_error="port 8000 in use")
    assert "port 8000 in use" in github.commented[-1][2] and qa.state == FAILED


@pytest.mark.parametrize("comment", [
    f"MAO-QA wrong DONE {A}", "MAO-QA KEY DONE", f"Looks fine. MAO-QA KEY DONE {A}", f"MAO-QA KEY done {A}",
    f"MAO-QA KEY HELD {A}",
])
def test_other_comments_do_not_count(qa, engine, github, comment):
    github.said.append(comment.replace("KEY", qa.key))
    engine.tick()
    assert qa.state == WAITING and not github.dispatched


def test_what_changed_after_the_qa_is_checked_again(qa, github, routines):
    qa.push(B)
    qa.done(A)
    assert qa.state == WAITING and len(routines.fired) == 3 and not github.dispatched
    qa.done(B)
    qa.finish(B)
    assert github.calls == [("merge", 1, B)]


def test_a_change_while_qa_yml_runs_is_checked_again(qa, github, routines):
    qa.done(A)
    qa.push(B)
    assert qa.state == WAITING and len(routines.fired) == 3


def test_qa_does_not_go_on_forever(qa, github, routines):
    for old, new in ((A, B), (B, C), (C, A)):
        qa.push(new)
        qa.done(old)
    assert "kept changing" in qa.state[1] and len(routines.fired) == 4 and not github.calls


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
    assert job(job_id)["state"] == "checking" and "did not say it was done" in job(job_id)["detail"]
    assert "needs a person" in job(job_id)["detail"] and not github.calls


def _refuse(*args):
    raise httpx.HTTPStatusError("no", request=httpx.Request("POST", "http://x"), response=httpx.Response(422))


@pytest.mark.parametrize("trouble, why", [
    (lambda gh: setattr(gh, "dispatch", _refuse), "could not start qa.yml"),
    (lambda gh: setattr(gh, "read_artifact", lambda *a: None), "no qa-result artifact"),
    (lambda gh: setattr(gh, "read_artifact", lambda *a: {"project": "lab", "sha": B, "passed": True}), "not about"),
    (lambda gh: setattr(gh, "read_artifact", lambda *a: {"project": "lab", "sha": A, "passed": "yes"}),
     "does not say whether it passed"),
])
def test_trouble_with_qa_yml_needs_a_person(qa, engine, github, trouble, why):
    trouble(github)
    qa.done(A)
    if github.dispatched:
        qa.finish(A)
    assert qa.state[0] == "checking" and "needs a person" in qa.state[1] and why in qa.state[1]
    engine.tick()
    assert len(github.dispatched) <= 1 and not github.calls and not github.commented


def test_a_run_that_never_shows_up_needs_a_person(qa, engine, github, clock):
    github.find_run = lambda *a: None
    qa.done(A)
    clock.advance(minutes=5)
    engine.tick()
    assert qa.state == RUNNING
    clock.advance(minutes=6)
    engine.tick()
    assert "needs a person" in qa.state[1] and "no qa.yml run named QA lab " + A in qa.state[1]


def test_without_a_qa_repository_it_stops_at_qa(add, engine, github, job, routines, clock, monkeypatch):
    monkeypatch.setattr(config, "QA_REPO", None)
    job_id = add(light=False)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    clock.advance(hours=24)
    engine.tick()
    assert job(job_id)["state"] == "checking" and "MAO_QA_REPO is not set" in job(job_id)["detail"]
    assert len(routines.fired) == 1 and not github.calls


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
    qa.done(A)
    qa.finish(A, passed=False)
    qa.pr["state"] = "closed"
    engine.tick()
    client.post(f"/jobs/{qa.id}/retry")
    engine.tick()
    branch = re.findall(r"claude/job-1-\d+", routines.fired[-1][2])[0]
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
    assert "QA repository" not in routines.fired[0][2]


def test_projects_without_qa_skip_it(client, add, engine, github, job, routines):
    assert client.patch("/projects/lab", json={"qa": False}).json()["qa"] is False
    job_id = add(light=False)
    engine.tick()
    pr = github.open("claude/job-1-1")
    github.checks[pr["head"]["sha"]] = "success"
    engine.tick()
    assert job(job_id)["state"] == "staged" and len(routines.fired) == 1 and not github.dispatched
    assert "QA repository" not in routines.fired[0][2]


def test_projects_get_qa_unless_said_otherwise(client, lab):
    assert lab["qa"] is True and client.get("/projects").json()[0]["qa"] is True
    body = {"id": "qa", "name": "QA", "repo": "me/qa", "routine_id": "trig_1", "qa": False}
    assert client.post("/projects", json=body).json()["qa"] is False
    assert client.patch("/projects/lab", json={"qa": None}).status_code == 400


def test_jobs_get_qa_unless_said_otherwise(client, lab):
    body = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"]}
    assert client.post("/jobs", json=body).json()["light"] is False


# --- the QA tests of a staged job reach the QA repository's main


@pytest.fixture
def staged(qa, github):
    """The job is on staging; its QA session pushed qa/job-1."""
    github.branches.add(("me/qa", "qa/job-1"))
    qa.done(A)
    qa.finish(A)
    assert qa.state[0] == "staged"
    return qa


def _events(job, job_id):
    return [(e["action"], e["detail"]) for e in job(job_id)["events"] if e["action"].startswith("qa_")]


def test_qa_tests_are_merged_once_their_check_passes(staged, engine, github, job):
    qa_pr = github.find_pr("me/qa", "qa/job-1", "main")
    assert qa_pr["state"] == "open" and "job 1" in qa_pr["title"]
    assert _events(job, staged.id) == [("qa_pr_opened", qa_pr["html_url"])]
    assert github.calls == [("merge", 1, A)], "waits for the test check"
    github.checks[qa_pr["head"]["sha"]] = "success"
    engine.tick()
    assert github.calls[1:] == [("merge", qa_pr["number"], qa_pr["head"]["sha"]), ("delete", "me/qa", "qa/job-1")]
    assert _events(job, staged.id)[-1] == ("qa_merged", qa_pr["html_url"])
    engine.tick()
    assert len(github.calls) == 3 and len(github.prs) == 3, "done once"
    assert staged.state[0] == "staged"


@pytest.mark.parametrize("trouble, why", [
    (lambda gh, pr: gh.checks.update({pr["head"]["sha"]: "failure"}), "test check"),
    (lambda gh, pr: pr.update(mergeable=False), "conflicts"),
    (lambda gh, pr: (gh.checks.update({pr["head"]["sha"]: "success"}), setattr(gh, "refuse_merge", True)),
     "refused to merge"),
])
def test_trouble_landing_qa_tests_is_left_for_a_person(staged, engine, github, job, trouble, why):
    qa_pr = github.find_pr("me/qa", "qa/job-1", "main")
    trouble(github, qa_pr)
    engine.tick()
    kind, detail = _events(job, staged.id)[-1]
    assert kind == "qa_needs_person" and why in detail and qa_pr["state"] == "open"
    assert ("delete", "me/qa", "qa/job-1") not in github.calls
    engine.tick()
    assert len(_events(job, staged.id)) == 2, "recorded once"


def test_no_qa_branch_is_recorded(qa, engine, github, job):
    qa.done(A)
    qa.finish(A)
    assert _events(job, qa.id) == [("qa_no_branch", "no branch qa/job-1 in me/qa")]
    assert len(github.prs) == 2


def test_a_cancelled_job_leaves_its_qa_branch_alone(qa, client, engine, github):
    github.branches.add(("me/qa", "qa/job-1"))
    client.post(f"/jobs/{qa.id}/cancel")
    engine.tick()
    assert len(github.prs) == 1 and ("me/qa", "qa/job-1") in github.branches


# --- a person re-runs a qa.yml check that ended in an error


def _checks(client, job_id):
    with client.app.state.db.transaction() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT q.* FROM qa_checks q JOIN runs r ON q.run_id = r.id WHERE r.job_id = ? ORDER BY q.id", (job_id,))]


def test_a_check_that_could_not_start_is_run_again(qa, engine, github, routines, client, job):
    github.branches.add(("me/qa", "qa/job-1"))
    dispatch, github.dispatch = github.dispatch, _refuse
    qa.done(A)
    assert "could not start qa.yml" in qa.state[1]
    github.dispatch = dispatch  # a person fixed the token
    r = client.post(f"/jobs/{qa.id}/qa-check/retry", json={"reason": "gave the token Actions write"})
    assert r.status_code == 200, r.text
    errored, new = _checks(client, qa.id)
    assert "could not start qa.yml" in errored["error"], "kept as history"
    assert (new["run_id"], new["sha"], new["ref"]) == (errored["run_id"], A, "qa/job-1")
    assert (new["dispatched_at"], new["error"], new["passed"]) == (None, None, None)
    assert [(e["action"], e["detail"]) for e in job(qa.id)["events"] if e["action"] == "qa_retried"] == [
        ("qa_retried", "gave the token Actions write")]

    engine.tick()
    assert github.dispatched == [("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": A})]
    assert qa.state == RUNNING and _checks(client, qa.id)[1]["dispatched_at"] is not None
    qa.finish(A)
    assert qa.state[0] == "staged" and len(routines.fired) == 2, "no new QA session"
    row, = client.get("/projects/lab/results").json()
    assert row["interventions"]["qa_retried"] == 1 and row["interventions"]["retried"] == 0
    assert row["attacks"][0]["verdict"] == "HELD", "the first check with a result counts"


def test_a_re_run_waits_for_its_own_run(qa, engine, github, client, clock):
    read, github.read_artifact = github.read_artifact, lambda *a: None
    qa.done(A)
    qa.finish(A)
    assert "no qa-result artifact" in qa.state[1]
    old = dict(github.runs[f"QA lab {A}"])
    clock.advance(hours=1)
    github.read_artifact = read
    assert client.post(f"/jobs/{qa.id}/qa-check/retry").status_code == 200
    engine.tick()
    assert len(github.dispatched) == 2
    find_run, github.find_run = github.find_run, lambda *a: old  # the new run has not shown up yet
    engine.tick()
    assert qa.state == RUNNING
    github.find_run = find_run
    qa.finish(A, passed=False)
    assert qa.state == FAILED and "https://github.com/run/2" in github.commented[-1][2]
    assert [e["detail"] for e in client.get(f"/jobs/{qa.id}").json()["events"] if e["action"] == "qa_retried"] == [""]


def test_a_re_run_that_errs_again_can_be_retried_again(qa, engine, github, client):
    github.dispatch = _refuse
    qa.done(A)
    assert client.post(f"/jobs/{qa.id}/qa-check/retry").status_code == 200
    engine.tick()
    assert "could not start qa.yml" in qa.state[1] and len(_checks(client, qa.id)) == 2
    assert client.post(f"/jobs/{qa.id}/qa-check/retry").status_code == 200
    assert len(_checks(client, qa.id)) == 3


def _wrong_state(client, job_id):
    r = client.post(f"/jobs/{job_id}/qa-check/retry")
    return r.status_code == 409 and r.json()["error"]["code"] == "WRONG_STATE"


def _failing_dispatch(qa, github, client, engine):
    github.dispatch = _refuse
    qa.done(A)


def _protected(qa, github, client, engine):
    _failing_dispatch(qa, github, client, engine)
    github.files[1] = [".github/workflows/ci.yml"]
    engine.tick()
    assert "changes .github/workflows/ci.yml" in qa.state[1]


@pytest.mark.parametrize("situation", [
    lambda qa, github, client, engine: None,  # no check yet
    lambda qa, github, client, engine: qa.done(A),  # running
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A, passed=False)),
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A)),
    lambda qa, github, client, engine: (_failing_dispatch(qa, github, client, engine),
                                        client.post(f"/jobs/{qa.id}/qa-check/retry")),  # not started again yet
    _protected,
    lambda qa, github, client, engine: (_failing_dispatch(qa, github, client, engine),
                                        client.post(f"/jobs/{qa.id}/cancel")),
], ids=["no check", "running", "failed", "passed", "retried", "protected", "cancelled"])
def test_only_a_check_that_ended_in_an_error_is_run_again(qa, engine, github, client, situation):
    situation(qa, github, client, engine)
    before = _checks(client, qa.id), len(client.get(f"/jobs/{qa.id}").json()["events"])
    assert _wrong_state(client, qa.id)
    assert (_checks(client, qa.id), len(client.get(f"/jobs/{qa.id}").json()["events"])) == before


def test_a_silent_qa_session_is_not_a_check_to_re_run(clock, qa, engine, client):
    clock.advance(hours=9)
    engine.tick()
    assert "did not say it was done" in qa.state[1] and _wrong_state(client, qa.id)


def test_an_error_on_an_older_commit_is_not_re_run(qa, engine, github, client):
    github.dispatch = _refuse
    qa.done(A)
    with client.app.state.db.transaction(write=True) as conn:  # the head moved on since the error
        conn.execute("UPDATE runs SET head_sha = ? WHERE kind = 'implement'", (B,))
    assert _wrong_state(client, qa.id)


# --- a person judges the QA tests that failed


def _judge(client, job_id, wrong, reason="test_divide expects 1/0 to be 0, the request says error"):
    return client.post(f"/jobs/{job_id}/qa-test/judge", json={"wrong": wrong, "reason": reason})


def _judged(job, job_id):
    return [e["detail"] for e in job(job_id)["events"] if e["action"] == "qa_judged"]


@pytest.fixture
def failed(qa, github):
    """The QA tests of qa/job-1 failed on the head A."""
    github.branches.add(("me/qa", "qa/job-1"))
    qa.done(A)
    qa.finish(A, passed=False)
    assert qa.state == FAILED
    return qa


def _dispute(qa, github, engine):
    github.said.append(f"MAO-QA-DISPUTE {A}\n\n`test_divide` contradicts the request")
    engine.tick()
    assert qa.state == DISPUTED


def test_right_tests_go_back_to_the_implement_session(failed, engine, github, client, job, routines):
    _dispute(failed, github, engine)
    r = _judge(client, failed.id, False, "Dividing by zero must fail")
    assert r.status_code == 200, r.text
    assert _judged(job, failed.id) == ["right: Dividing by zero must fail"]
    engine.tick()
    assert failed.state == FAILED and job(failed.id)["stage"] == "qa"
    body = github.commented[-1][2]
    assert body.split("\n") == [f"MAO-QA-JUDGED {A} right", "",
                                "A person checked the failing QA tests: they are right. Fix the code.", "",
                                "Dividing by zero must fail"]
    comments = len(github.commented)
    engine.tick()
    assert failed.state == FAILED and len(github.commented) == comments, "commented once"
    failed.push(B)  # the implement session fixes the code
    failed.finish(B)
    assert failed.state[0] == "staged" and len(routines.fired) == 2


def test_a_judged_head_is_not_stopped_by_its_dispute(failed, engine, github, client):
    assert _judge(client, failed.id, False).status_code == 200
    engine.tick()
    github.said.append(f"MAO-QA-DISPUTE {A}")
    engine.tick()
    assert failed.state == FAILED


def test_wrong_tests_are_fixed_by_a_new_qa_session(failed, engine, github, client, job, routines):
    _dispute(failed, github, engine)
    first_key = failed.key
    r = _judge(client, failed.id, True, "Dividing by zero is allowed\nsee the request")
    assert r.status_code == 200, r.text
    assert _judged(job, failed.id) == ["wrong: Dividing by zero is allowed\nsee the request"]
    engine.tick()
    assert failed.state == WAITING and len(routines.fired) == 3 and failed.key != first_key
    assert job(failed.id)["runs"][-1]["kind"] == "qa"
    engine.tick()
    assert len(routines.fired) == 3, "one fix session"

    failed.done(A)  # the same head: no new commit
    assert github.dispatched[-1] == ("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": A})
    assert failed.state == RUNNING and len(github.dispatched) == 2
    failed.finish(A)
    assert failed.state[0] == "staged" and github.calls == [("merge", 1, A)]


def test_the_fix_session_is_told_which_tests_to_fix_and_why(failed, engine, client, routines):
    _judge(client, failed.id, True, "Dividing by zero is allowed\nsee the request")
    engine.tick()
    text = routines.fired[-1][2]
    flat = " ".join(text.split())
    assert "- `test_divide`: 1/0" in text
    assert "> Dividing by zero is allowed\n> see the request" in text
    assert "Fix only these tests on `qa/job-1` so they test the request correctly" in flat
    assert "Keep every other test, and every rule of the QA session below" in flat
    assert "Please add it" in text and "it works" in text and "`me/qa`" in text and "access `push`" in text
    assert "push nothing to `me/lab`" in flat and "## Tests" in text
    assert f"MAO-QA {failed.key} DONE {A}" in text


def test_fixed_tests_that_fail_again_wait_for_a_fix(failed, engine, github, client, routines):
    _judge(client, failed.id, True)
    engine.tick()
    failed.done(A)
    failed.finish(A, passed=False)
    assert failed.state == FAILED and len(routines.fired) == 3
    github.said.append(f"MAO-QA-DISPUTE {A}")
    engine.tick()
    assert failed.state == FAILED and len(routines.fired) == 3, "the head is judged; no new session by itself"
    assert _judge(client, failed.id, False).status_code == 200, "the new check can be judged too"


def test_a_fix_session_that_could_not_start_is_started_again(failed, engine, client, routines):
    _judge(client, failed.id, True)
    routines.error = StartRefused("busy")
    engine.tick()
    assert failed.state == ("checking", "could not start the QA session: busy")
    routines.error = None
    engine.tick()
    assert failed.state == WAITING and len(routines.fired) == 4
    assert f"MAO-QA {failed.key} DONE {A}" in routines.fired[-1][2] and "`test_divide`" in routines.fired[-1][2]


def test_a_later_judgement_replaces_one_not_acted_on(failed, engine, github, client, job, routines):
    _judge(client, failed.id, True)
    _judge(client, failed.id, False, "On second thought, right")
    engine.tick()
    assert len(routines.fired) == 2 and github.commented[-1][2].endswith("On second thought, right")
    assert _judged(job, failed.id) == [
        "wrong: test_divide expects 1/0 to be 0, the request says error", "right: On second thought, right"]


def _judge_refused(client, job_id):
    r = _judge(client, job_id, True)
    return r.status_code == 409 and r.json()["error"]["code"] == "WRONG_STATE"


@pytest.mark.parametrize("situation", [
    lambda qa, github, client, engine: None,  # no check yet
    lambda qa, github, client, engine: qa.done(A),  # running
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A)),  # passed
    lambda qa, github, client, engine: _failing_dispatch(qa, github, client, engine),  # error
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A, passed=False),
                                        _judge(client, qa.id, True), engine.tick()),  # the fix session works
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A, passed=False), client.post(f"/jobs/{qa.id}/cancel")),
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A, passed=False),
                                        github.files.update({1: [".github/x"]}), engine.tick()),  # stopped otherwise
    lambda qa, github, client, engine: (qa.done(A), qa.finish(A, passed=False),
                                        github.checks.update({B: "pending"}), qa.push(B)),  # the head moved on
], ids=["no check", "running", "passed", "error", "fixing", "cancelled", "protected", "new head"])
def test_only_failed_qa_tests_can_be_judged(qa, engine, github, client, situation):
    situation(qa, github, client, engine)
    before = _checks(client, qa.id), len(client.get(f"/jobs/{qa.id}").json()["events"])
    assert _judge_refused(client, qa.id)
    assert (_checks(client, qa.id), len(client.get(f"/jobs/{qa.id}").json()["events"])) == before


@pytest.mark.parametrize("body", [{"wrong": True}, {"wrong": True, "reason": ""}, {"wrong": True, "reason": "  "},
                                  {"reason": "why"}, None])
def test_a_judgement_needs_a_reason(failed, client, job, body):
    assert client.post(f"/jobs/{failed.id}/qa-test/judge", json=body).status_code == 400
    assert _judged(job, failed.id) == []


def test_judging_an_unknown_job_is_404(client, lab):
    assert _judge(client, 99, True).status_code == 404


def test_judgements_are_counted_as_interventions(failed, engine, client):
    _judge(client, failed.id, False)
    _judge(client, failed.id, False)
    row, = client.get("/projects/lab/results").json()
    assert row["interventions"]["qa_judged"] == 2 and row["interventions"]["qa_retried"] == 0


def test_judge_qa_test_tool(failed, engine, client, job):
    def tool(**arguments):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "judge_qa_test", "arguments": arguments}})
        return r.json()["result"]
    assert "isError" not in tool(job_id=failed.id, wrong=False, reason="right")
    assert _judged(job, failed.id) == ["right: right"]
    assert tool(job_id=failed.id, wrong=False)["isError"] is True
    engine.tick()
    failed.push(B)
    assert tool(job_id=failed.id, wrong=True, reason="r")["isError"] is True


def test_qa_sessions_are_told_not_to_hard_code_changing_values(qa, routines):
    tests = " ".join(routines.fired[1][2].split()).split("## Tests", 1)[1].split("##", 1)[0]
    assert ("Do not hard-code values that change as the project evolves, such as a schema version or a count of tables;"
            " check behaviour instead.") in tests
