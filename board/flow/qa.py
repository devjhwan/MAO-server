"""Judges the QA session on a pull request: may it merge now?

A `qa` session looks at one commit and comments a verdict with the secret key only it was given:
BROKEN with a commit that adds failing tests, after which the tests must pass unchanged; HELD with a commit
that adds passing tests; or HELD naming the commit it looked at, when it added nothing.
"""

import re
from typing import NamedTuple

from board.flow.github import GitHub
from board.flow.prompt import verdict_line

MAX_FILES = 300  # what GitHub lists when it compares commits


class NeedsPerson(Exception):
    """The server must not decide this alone."""


class Verdict(NamedTuple):
    broken: bool
    sha: str
    text: str


def find_verdict(comments: list[str], key: str) -> Verdict | None:
    for text in comments:
        first = text.strip().partition("\n")[0].strip()
        m = re.fullmatch(verdict_line(key, "(HELD|BROKEN)", "([0-9a-f]{40})"), first)
        if m:
            return Verdict(m[1] == "BROKEN", m[2], text)
    return None


def check_added(github: GitHub, repo: str, looked_at: str, tests: str) -> set[str]:
    """`tests` only added new files to `looked_at`. Returns their names."""
    added = _changes(github, repo, looked_at, tests)
    if not added:
        raise NeedsPerson("the QA session added no tests")
    if any(f["status"] != "added" for f in added):
        raise NeedsPerson("the QA session changed existing files")
    return {f["filename"] for f in added}


def check_tests_commit(github: GitHub, repo: str, looked_at: str, tests: str) -> None:
    """After HELD with tests: `tests` is one commit right on `looked_at` that only adds new files."""
    check_added(github, repo, looked_at, tests)
    if github.compare(repo, looked_at, tests)["ahead_by"] != 1:
        raise NeedsPerson("the tests of the QA session are not one commit on the commit it checked")


def check_fixed(github: GitHub, repo: str, looked_at: str, tests: str, head: str) -> None:
    """After BROKEN: `tests` only added files to `looked_at`, and `head` builds on it without touching them."""
    names = check_added(github, repo, looked_at, tests)
    touched = {n for f in _changes(github, repo, tests, head) for n in (f["filename"], f.get("previous_filename"))}
    if names & touched:
        raise NeedsPerson(f"tests of the QA session were changed: {', '.join(sorted(names & touched))}")


def _changes(github: GitHub, repo: str, base: str, head: str) -> list[dict]:
    found = github.compare(repo, base, head)
    if found["status"] not in ("ahead", "identical") or len(found["files"]) >= MAX_FILES:
        raise NeedsPerson("commits of the QA session are missing from the branch")
    return found["files"]
