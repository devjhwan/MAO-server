"""scripts/grade.py: hidden tests on one commit."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "grade.py"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files):
    for name, text in files.items():
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    """A repo with a buggy and a fixed commit, and hidden tests in a repo of their own."""
    repo, hidden = tmp_path / "repo", tmp_path / "hidden"
    repo.mkdir(), hidden.mkdir()
    git(repo, "init", "-q"), git(hidden, "init", "-q")
    buggy = commit(repo, {"calc.py": "def divide(a, b):\n    return a / b if b else 0\n"})
    fixed = commit(repo, {"calc.py": "def divide(a, b):\n    return a / b\n"})
    (hidden / "booking").mkdir()
    tests = commit(hidden, {"booking/test_divide.py": (
        "import pytest\nfrom calc import divide\n\n"
        "def test_divides():\n    assert divide(6, 3) == 2\n\n"
        "def test_zero_raises():\n    with pytest.raises(ZeroDivisionError):\n        divide(1, 0)\n")})
    return repo, hidden / "booking", buggy, fixed, tests


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=120)


def test_grades_each_commit(project):
    repo, tests, buggy, fixed, tests_commit = project
    before = run("--repo", repo, "--commit", buggy, "--tests", tests)
    assert before.returncode == 0, before.stderr
    got = json.loads(before.stdout)
    assert (got["commit_sha"], got["tests_commit"], got["passed"], got["failed"]) == (buggy, tests_commit, 1, 1)
    assert {r["id"].rsplit("::", 1)[1]: r["outcome"] for r in got["results"]} == {
        "test_divides": "passed", "test_zero_raises": "failed"}
    after = json.loads(run("--repo", repo, "--commit", fixed[:10], "--tests", tests).stdout)
    assert (after["commit_sha"], after["passed"], after["failed"]) == (fixed, 2, 0)
    assert git(repo, "rev-parse", "HEAD") == fixed and not (repo / "hidden_tests").exists(), "the repo is untouched"


def test_invalid_tests_are_left_out(project, tmp_path):
    repo, tests, buggy, _, _ = project
    test_id = next(r["id"] for r in json.loads(run("--repo", repo, "--commit", buggy, "--tests", tests).stdout)["results"]
                   if r["id"].endswith("test_zero_raises"))
    listed = tmp_path / "invalid.txt"
    listed.write_text(f"# contradicts the request\n{test_id}\n")
    got = json.loads(run("--repo", repo, "--commit", buggy, "--tests", tests, "--invalid", listed).stdout)
    assert (got["passed"], got["failed"], got["invalid"]) == (1, 0, 1)
    listed.write_text("hidden_tests.nope::test_x\n")
    assert "not found" in run("--repo", repo, "--commit", buggy, "--tests", tests, "--invalid", listed).stderr


def test_uncommitted_hidden_tests_are_refused(project):
    repo, tests, buggy, _, _ = project
    (tests / "test_new.py").write_text("def test_x():\n    pass\n")
    done = run("--repo", repo, "--commit", buggy, "--tests", tests)
    assert done.returncode == 1 and "uncommitted" in done.stderr


@pytest.mark.parametrize("change, error", [
    ({"--commit": "f" * 40}, "git checkout"), ({"--tests": "nope"}, "no hidden tests"),
    ({"--setup": "exit 3"}, "setup failed"),
])
def test_what_cannot_be_graded_exits_1(project, tmp_path, change, error):
    repo, tests, buggy, _, _ = project
    args = {"--repo": repo, "--commit": buggy, "--tests": tests}
    args.update({k: (tmp_path / v if k == "--tests" else v) for k, v in change.items()})
    done = run(*[x for kv in args.items() for x in kv])
    assert done.returncode == 1 and error in done.stderr
