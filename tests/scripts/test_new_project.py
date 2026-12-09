"""scripts/new_project.py: a new project's repository, protected before Claude is invited, and its MAO registration."""

import base64
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("new_project", Path(__file__).resolve().parents[2] / "scripts" / "new_project.py")
new_project = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(new_project)


class FakeGitHub:
    """Just enough of the GitHub API, in memory. `calls` keeps every change in order."""

    def __init__(self, login="devjhwan", default_branch="main"):
        self.login, self.default_branch = login, default_branch
        self.repo, self.files, self.refs, self.rulesets, self.hooks, self.calls = None, {}, {}, [], [], []

    def call(self, method, path, body=None, missing_ok=False):
        if method != "GET":
            self.calls.append((method, path.split("?")[0]))
        r = "/repos/devjhwan/booking"
        if (method, path) == ("GET", "/user"):
            return {"login": self.login}
        if path == r and method == "GET":
            return self.repo if self.repo or not missing_ok else None
        if (method, path) == ("POST", "/user/repos"):
            assert body == {"name": "booking", "private": False}
            self.repo = {"default_branch": self.default_branch}
            return self.repo
        if path == r and method == "PATCH":
            self.repo.update(body)
            return self.repo
        if path.startswith(f"{r}/contents/"):
            name = path.removeprefix(f"{r}/contents/")
            if method == "GET":
                return {"path": name} if name in self.files else None
            self.files[name] = base64.b64decode(body["content"]).decode()
            self.refs.setdefault("main", "sha-main")
            return {}
        if path.startswith(f"{r}/git/ref/heads/"):
            branch = path.rsplit("/", 1)[1]
            return {"object": {"sha": self.refs[branch]}} if branch in self.refs else None
        if path == f"{r}/git/refs":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return {}
        if path.startswith(f"{r}/rulesets"):
            if method == "GET":
                return self.rulesets
            self.rulesets.append(body)
            return body
        if path == f"{r}/collaborators/devjhwan-claude":
            assert body == {"permission": "push"}
            return {}
        if path.startswith(f"{r}/hooks"):
            if method == "GET":
                return self.hooks
            self.hooks.append(body)
            return body
        raise AssertionError(f"unexpected {method} {path}")


class FakeMao:
    def __init__(self):
        self.projects = []

    def call(self, method, path, body=None, missing_ok=False):
        if method == "GET":
            return self.projects
        self.projects.append(body)
        return body


def run(github, mao, secret="hook-secret", name="booking"):
    new_project.create(name, "devjhwan", "devjhwan-claude", "trig_1", github, mao, secret, "https://mao.test",
                       say=lambda text: None)


def test_a_new_project(tmp_path):
    github, mao = FakeGitHub(), FakeMao()
    run(github, mao)
    assert set(github.files) == {"README.md", ".github/CODEOWNERS", ".github/workflows/ci.yml"}
    assert github.files[".github/CODEOWNERS"] == "* @devjhwan\n"
    assert "  test:\n" in github.files[".github/workflows/ci.yml"]
    assert github.refs == {"main": "sha-main", "staging": "sha-main"}
    assert github.repo["delete_branch_on_merge"] is True
    main, staging = github.rulesets
    assert main["name"] == "protect-main" and main["bypass_actors"] == []
    reviews = {r["type"]: r.get("parameters") for r in main["rules"]}["pull_request"]
    assert reviews["required_approving_review_count"] == 1 and reviews["require_code_owner_review"] is True
    assert {r["type"]: r.get("parameters") for r in staging["rules"]}["pull_request"]["required_approving_review_count"] == 0
    for rules in (main["rules"], staging["rules"]):
        assert {"deletion", "non_fast_forward", "required_status_checks"} <= {r["type"] for r in rules}
    changes = [path for _, path in github.calls]
    assert changes.index("/repos/devjhwan/booking/rulesets") < changes.index(
        "/repos/devjhwan/booking/collaborators/devjhwan-claude"), "protected before Claude can write"
    assert github.hooks[0]["config"] == {"url": "https://mao.test/webhooks/github", "content_type": "json",
                                         "secret": "hook-secret"}
    assert mao.projects == [{"id": "booking", "name": "booking", "repo": "devjhwan/booking", "routine_id": "trig_1",
                             "checks": ["test"]}]


def test_running_again_adds_nothing(tmp_path):
    github, mao = FakeGitHub(), FakeMao()
    run(github, mao)
    before = list(github.calls)
    run(github, mao)
    again = github.calls[len(before):]
    assert all(method in ("PATCH", "PUT") for method, _ in again), again  # settings and the invitation, both idempotent
    assert len(github.rulesets) == 2 and len(github.hooks) == 1 and len(mao.projects) == 1


def test_without_a_webhook_secret_there_is_no_webhook():
    github = FakeGitHub()
    run(github, FakeMao(), secret=None)
    assert github.hooks == []


@pytest.mark.parametrize("github, name, why", [
    (FakeGitHub(), "Booking", "lowercase"), (FakeGitHub(), "a" * 33, "lowercase"), (FakeGitHub(), "-x", "lowercase"),
    (FakeGitHub(login="devjhwan-claude"), "booking", "devjhwan-claude's"),
    (FakeGitHub(default_branch="master"), "booking", "not main"),
])
def test_it_stops_when_something_is_wrong(github, name, why):
    with pytest.raises(new_project.Stop, match=why):
        run(github, FakeMao(), name=name)
    assert not any(path.endswith("/collaborators/devjhwan-claude") for _, path in github.calls)


def test_main_needs_both_tokens(monkeypatch, capsys):
    monkeypatch.delenv("OWNER_GITHUB_TOKEN", raising=False)
    assert new_project.main(["booking"]) == 1
    assert "OWNER_GITHUB_TOKEN" in capsys.readouterr().err
