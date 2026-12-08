"""Judges the attack on a pull request: may it merge now?

A `break` session looks at one commit and comments a verdict with the secret key only it was given:
HELD, or BROKEN with a commit that adds failing tests. After BROKEN the tests must pass unchanged.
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


def check_fixed(github: GitHub, repo: str, attacked: str, tests: str, head: str) -> None:
    """After BROKEN: `tests` only added files to `attacked`, and `head` builds on it without touching them."""
    added = _changes(github, repo, attacked, tests)
    if not added:
        raise NeedsPerson("the attacking session added no tests")
    if any(f["status"] != "added" for f in added):
        raise NeedsPerson("the attacking session changed existing files")
    names = {f["filename"] for f in added}
    touched = {n for f in _changes(github, repo, tests, head) for n in (f["filename"], f.get("previous_filename"))}
    if names & touched:
        raise NeedsPerson(f"tests of the attack were changed: {', '.join(sorted(names & touched))}")


def _changes(github: GitHub, repo: str, base: str, head: str) -> list[dict]:
    found = github.compare(repo, base, head)
    if found["status"] not in ("ahead", "identical") or len(found["files"]) >= MAX_FILES:
        raise NeedsPerson("commits of the attack are missing from the branch")
    return found["files"]
