"""What is really sent to GitHub and the routine API, and how answers are read."""

import io
import json
import zipfile
from datetime import datetime, timezone

import httpx
import pytest


from board.flow.github import GitHub
from board.flow.routines import Routines, StartRefused, StartUnknown


def github(answer):
    seen = []

    def handle(request):
        seen.append(request)
        result = answer(request)
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)
    return GitHub("secret", httpx.MockTransport(handle)), seen


def run(status="completed", conclusion="success", app="github-actions"):
    return {"status": status, "conclusion": conclusion, "app": {"slug": app}}


@pytest.mark.parametrize("runs, expected", [
    ([], "pending"),
    ([run()], "success"),
    ([run(app="someone-else")], "pending"),
    ([run(), run("in_progress", None)], "pending"),
    ([run(), run(conclusion="failure")], "failure"),
    ([run(conclusion="skipped")], "failure"),
])
def test_check(runs, expected):
    gh, seen = github(lambda r: {"check_runs": runs})
    assert gh.check("me/lab", "abc", "test") == expected
    assert seen[0].url.path == "/repos/me/lab/commits/abc/check-runs" and seen[0].url.params["check_name"] == "test"


def test_find_pr_asks_only_for_branches_of_the_repository():
    gh, seen = github(lambda r: [])
    assert gh.find_pr("me/lab", "claude/job-1-1", "staging") is None
    assert seen[0].url.params["head"] == "me:claude/job-1-1"
    assert seen[0].headers["authorization"] == "Bearer secret"


def test_commit_time_is_the_committer_date():
    gh, seen = github(lambda r: {"commit": {"author": {"date": "2026-01-01T00:00:00Z"},
                                            "committer": {"date": "2026-01-02T00:00:00Z"}}})
    assert gh.commit_time("me/lab", "abc") == "2026-01-02T00:00:00Z"
    assert seen[0].url.path == "/repos/me/lab/commits/abc"


def test_merge_is_bound_to_the_checked_commit():
    gh, seen = github(lambda r: {"merged": True})
    gh.merge_pr("me/lab", 3, "abc")
    assert json.loads(seen[0].content) == {"sha": "abc", "merge_method": "merge"}
    gh, _ = github(lambda r: httpx.Response(409))
    with pytest.raises(httpx.HTTPStatusError):
        gh.merge_pr("me/lab", 3, "abc")


def test_changed_files_reads_every_page_and_old_names():
    pages = {"1": [{"filename": f"f{i}"} for i in range(100)],
             "2": [{"filename": "ci.yml", "previous_filename": ".github/workflows/ci.yml"}]}
    gh, _ = github(lambda r: pages[r.url.params["page"]])
    files = gh.changed_files("me/lab", 1)
    assert len(files) == 102 and ".github/workflows/ci.yml" in files


def test_dispatch_starts_a_workflow_on_a_ref():
    gh, seen = github(lambda r: httpx.Response(204))
    gh.dispatch("me/qa", "qa.yml", "qa/job-1", {"project": "lab", "sha": "abc"})
    assert seen[0].method == "POST" and seen[0].url.path == "/repos/me/qa/actions/workflows/qa.yml/dispatches"
    assert json.loads(seen[0].content) == {"ref": "qa/job-1", "inputs": {"project": "lab", "sha": "abc"}}


def test_find_run_takes_the_newest_with_the_name():
    runs = [{"id": 1, "display_title": "QA lab abc", "created_at": "2026-01-01T00:00:00Z"},
            {"id": 3, "display_title": "QA lab abc", "created_at": "2026-01-02T00:00:00Z"},
            {"id": 4, "display_title": "QA lab abd", "created_at": "2026-01-03T00:00:00Z"}]
    gh, seen = github(lambda r: {"workflow_runs": runs})
    assert gh.find_run("me/qa", "qa.yml", "QA lab abc")["id"] == 3
    assert seen[0].url.params["event"] == "workflow_dispatch"
    assert gh.find_run("me/qa", "qa.yml", "QA lab xyz") is None


def _zip(name, content):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, content)
    return out.getvalue()


def test_read_artifact_follows_the_download_without_the_token():
    def answer(request):
        if request.url.path.endswith("/artifacts"):
            return {"artifacts": [{"name": "qa-result", "expired": False,
                                   "archive_download_url": "https://api.github.com/repos/me/qa/actions/artifacts/9/zip"}]}
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://blob.example/x.zip"})
        return httpx.Response(200, content=_zip("qa-result.json", '{"passed": true}'))
    gh, seen = github(answer)
    assert gh.read_artifact("me/qa", 7, "qa-result", "qa-result.json") == {"passed": True}
    assert seen[0].url.path == "/repos/me/qa/actions/runs/7/artifacts"
    assert seen[-1].url.host == "blob.example" and "authorization" not in seen[-1].headers


def test_read_artifact_without_one():
    gh, _ = github(lambda r: {"artifacts": [{"name": "qa-result", "expired": True}]})
    assert gh.read_artifact("me/qa", 7, "qa-result", "qa-result.json") is None


@pytest.mark.parametrize("status, exists", [(200, True), (404, False)])
def test_branch_exists(status, exists):
    gh, seen = github(lambda r: httpx.Response(status, json={}))
    assert gh.branch_exists("me/qa", "qa/job-1") is exists
    assert seen[0].url.path == "/repos/me/qa/branches/qa/job-1"


@pytest.mark.parametrize("status", [204, 404, 422])
def test_delete_branch_that_may_be_gone(status):
    gh, seen = github(lambda r: httpx.Response(status))
    gh.delete_branch("me/qa", "qa/job-1")
    assert seen[0].method == "DELETE" and seen[0].url.path == "/repos/me/qa/git/refs/heads/qa/job-1"


def test_comment():
    gh, seen = github(lambda r: {"id": 1})
    gh.comment("me/lab", 3, "hi")
    assert seen[0].url.path == "/repos/me/lab/issues/3/comments" and json.loads(seen[0].content) == {"body": "hi"}


def fire(answer):
    return Routines(httpx.MockTransport(answer)).fire("trig_1", "secret", "hello")


def test_fire():
    def answer(request):
        assert request.url == "https://api.anthropic.com/v1/claude_code/routines/trig_1/fire"
        assert request.headers["authorization"] == "Bearer secret"
        assert request.headers["anthropic-beta"] == "experimental-cc-routine-2026-04-01"
        assert json.loads(request.content) == {"text": "hello"}
        return httpx.Response(200, json={"claude_code_session_url": "https://s"})
    assert fire(answer) == "https://s"


def _raise(exc):
    def answer(request):
        raise exc
    return answer


@pytest.mark.parametrize("answer, error", [
    (lambda r: httpx.Response(401, text="bad token"), StartRefused),
    (lambda r: httpx.Response(429), StartRefused),
    (_raise(httpx.ConnectError("x")), StartRefused),
    (lambda r: httpx.Response(502), StartUnknown),
    (lambda r: httpx.Response(200, json={}), StartUnknown),
    (_raise(httpx.ReadTimeout("x")), StartUnknown),
])
def test_fire_errors(answer, error):
    with pytest.raises(error) as caught:
        fire(answer)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("answer, retry", [
    (_raise(httpx.ConnectError("x")), True),
    (_raise(httpx.ConnectTimeout("x")), True),
    (lambda r: httpx.Response(429), True),
    (lambda r: httpx.Response(401), False),
    (lambda r: httpx.Response(403), False),
    (lambda r: httpx.Response(404), False),
    (lambda r: httpx.Response(302), False),
])
def test_only_unreached_and_429_may_be_tried_again(answer, retry):
    with pytest.raises(StartRefused) as caught:
        fire(answer)
    assert caught.value.retry is retry and caught.value.retry_at is None


@pytest.mark.parametrize("header, at", [
    ("120", datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc)),
    ("Thu, 01 Jan 2026 01:30:00 GMT", datetime(2026, 1, 1, 1, 30, tzinfo=timezone.utc)),
    ("99999999999999", datetime.max.replace(tzinfo=timezone.utc)),
    ("soon", None),
])
def test_retry_after_in_seconds_or_as_a_date(clock, header, at):
    with pytest.raises(StartRefused) as caught:
        fire(lambda r: httpx.Response(429, headers={"Retry-After": header}))
    assert caught.value.retry and caught.value.retry_at == at
