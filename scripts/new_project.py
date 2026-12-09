"""Create a public GitHub repository for a new project and connect it to MAO-server.

Run by the "New project" workflow, after the repository owner approves it (environment `new-project`).
Every step checks first, so running it again after a failure finishes what is left and changes nothing else.
Standard library only.

Environment:
    OWNER_GITHUB_TOKEN         fine-grained token of the owner: Administration, Contents, Webhooks, Workflows
    MAO_ADMIN_TOKEN            to register the project with MAO-server
    MAO_GITHUB_WEBHOOK_SECRET  optional: without it MAO checks the repository every two minutes instead

Usage:
    python scripts/new_project.py NAME [--owner devjhwan] [--claude devjhwan-claude] [--mao URL] [--routine trig_...]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request

GITHUB = "https://api.github.com"
ACTIONS_APP = 15368  # GitHub Actions, the app behind the `test` check
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def first_files(owner: str, name: str) -> dict[str, str]:
    """The first commit of a new project: who must approve, and a `test` check that passes with no tests yet."""
    return {
        "README.md": f"# {name}\n",
        ".github/CODEOWNERS": f"* @{owner}\n",
        ".github/workflows/ci.yml": """name: ci

on:
  pull_request:
  push:
    branches: [main, staging]

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: if [ -f pyproject.toml ]; then pip install -e ".[dev]"; else pip install pytest; fi
      # pytest exits 5 when there are no tests yet
      - run: pytest -q || [ $? -eq 5 ]
""",
    }


def ruleset(branch: str) -> dict:
    """main: a person approves as code owner. staging: MAO merges once checks pass. Neither can be deleted or rewritten."""
    person = branch == "main"
    return {
        "name": f"protect-{branch}", "target": "branch", "enforcement": "active", "bypass_actors": [],
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": int(person), "dismiss_stale_reviews_on_push": person,
                "require_code_owner_review": person, "require_last_push_approval": False,
                "required_review_thread_resolution": False}},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "required_status_checks": [{"context": "test", "integration_id": ACTIONS_APP}]}},
        ],
    }


class Stop(Exception):
    pass


class Api:
    """JSON over HTTPS. `call` returns None for 404 when `missing_ok`."""

    def __init__(self, base: str, token: str, github: bool = True) -> None:
        self.base, self.headers = base.rstrip("/"), {"Authorization": f"Bearer {token}", "User-Agent": "mao-new-project"}
        if github:
            self.headers |= {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

    def call(self, method: str, path: str, body: dict | None = None, missing_ok: bool = False):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={**self.headers, **({"Content-Type": "application/json"} if data else {})})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise Stop(f"{method} {path}: {exc.code} {exc.read().decode()[:500]}") from None
        return json.loads(text) if text else {}


def create(name: str, owner: str, claude: str, routine: str, github: Api, mao: Api, webhook_secret: str | None,
           mao_url: str, say=print) -> None:
    if not NAME.match(name):
        raise Stop(f"name must be lowercase letters, digits and -, at most 32: {name!r}")
    login = github.call("GET", "/user")["login"]
    if login != owner:
        raise Stop(f"the token is {login}'s, not {owner}'s")
    repo = f"/repos/{owner}/{name}"

    if github.call("GET", repo, missing_ok=True) is None:
        github.call("POST", "/user/repos", {"name": name, "private": False})
    github.call("PATCH", repo, {"delete_branch_on_merge": True, "has_wiki": False})
    say("repository: done")

    # An empty repository takes its first file on the default branch, so no branch is named.
    for path, text in first_files(owner, name).items():
        if github.call("GET", f"{repo}/contents/{path}", missing_ok=True) is None:
            github.call("PUT", f"{repo}/contents/{path}", {
                "message": f"Add {path}", "content": base64.b64encode(text.encode()).decode()})
    if github.call("GET", repo)["default_branch"] != "main":
        raise Stop("the default branch is not main: set GitHub's default branch name to main")
    main = github.call("GET", f"{repo}/git/ref/heads/main")["object"]["sha"]
    if github.call("GET", f"{repo}/git/ref/heads/staging", missing_ok=True) is None:
        github.call("POST", f"{repo}/git/refs", {"ref": "refs/heads/staging", "sha": main})
    say("first commit and branches: done")

    # Protect the branches before Claude can write to the repository.
    existing = {r["name"] for r in github.call("GET", f"{repo}/rulesets?per_page=100")}
    for branch in ("main", "staging"):
        if f"protect-{branch}" not in existing:
            github.call("POST", f"{repo}/rulesets", ruleset(branch))
    say("protection: done")

    github.call("PUT", f"{repo}/collaborators/{claude}", {"permission": "push"})
    say(f"invitation: done ({claude})")

    hook_url = f"{mao_url.rstrip('/')}/webhooks/github"
    if webhook_secret and hook_url not in {h["config"].get("url") for h in github.call("GET", f"{repo}/hooks?per_page=100")}:
        github.call("POST", f"{repo}/hooks", {
            "events": ["pull_request", "check_run", "issue_comment"],
            "config": {"url": hook_url, "content_type": "json", "secret": webhook_secret}})
    say("webhook: done" if webhook_secret else "webhook: skipped, MAO checks every two minutes")

    if name not in {p["id"] for p in mao.call("GET", "/projects")}:
        mao.call("POST", "/projects", {"id": name, "name": name, "repo": f"{owner}/{name}", "routine_id": routine,
                                       "checks": ["test"]})
    say("MAO: registered; it accepts the invitation for Claude")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name")
    parser.add_argument("--owner", default="devjhwan")
    parser.add_argument("--claude", default="devjhwan-claude")
    parser.add_argument("--mao", default="https://mao-server.onrender.com")
    parser.add_argument("--routine", default="trig_01XC2ZhJzFTHk7xJodUiwFnp")
    args = parser.parse_args(argv)
    try:
        token, admin = os.environ.get("OWNER_GITHUB_TOKEN"), os.environ.get("MAO_ADMIN_TOKEN")
        if not token or not admin:
            raise Stop("OWNER_GITHUB_TOKEN and MAO_ADMIN_TOKEN are needed")
        create(args.name, args.owner, args.claude, args.routine, Api(GITHUB, token), Api(args.mao, admin, github=False),
               os.environ.get("MAO_GITHUB_WEBHOOK_SECRET") or None, args.mao)
    except Stop as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
