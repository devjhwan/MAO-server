"""What is really sent to GitHub and the routine API, and how answers are read."""

import json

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


def test_accept_invitations_only_to_projects():
    invitations = [{"id": 1, "repository": {"full_name": "Me/Lab"}}, {"id": 2, "repository": {"full_name": "other/x"}}]
    gh, seen = github(lambda r: invitations if r.method == "GET" else httpx.Response(204))
    assert gh.accept_invitations({"me/lab"}) == ["me/lab"]
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/user/repository_invitations"), ("PATCH", "/user/repository_invitations/1")]
