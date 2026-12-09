"""Run hidden tests on one commit of a project and print the result as JSON.

The commit is checked out in a temporary directory, the hidden tests are copied into it as `hidden_tests/`,
and the tests run there with pytest. Nothing is pushed or kept. Exits 0 whether the tests pass or fail,
and 1 when it could not grade at all.

Usage:
    python scripts/grade.py --repo URL_OR_PATH --commit SHA --tests DIR [--setup CMD] [--invalid FILE]

--setup  runs in the checkout before the tests, e.g. "pip install -e .[dev]"
--invalid  lists hidden tests to leave out (one id per line, as printed in "results"; # starts a comment)
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

HIDDEN = "hidden_tests"


class GradeError(Exception):
    pass


def _git(*args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode != 0:
        raise GradeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _tests_commit(tests: Path) -> str | None:
    """The commit of the hidden tests, if they are in a git checkout with nothing uncommitted."""
    try:
        top = Path(_git("rev-parse", "--show-toplevel", cwd=tests))
        if _git("status", "--porcelain", "--", str(tests.resolve().relative_to(top)), cwd=top):
            raise GradeError(f"{tests} has uncommitted changes: grade only committed hidden tests")
        return _git("rev-parse", "HEAD", cwd=top)
    except GradeError as exc:
        if "uncommitted" in str(exc):
            raise
        return None


def _outcomes(report: Path) -> dict[str, str]:
    outcomes = {}
    for case in ET.parse(report).iter("testcase"):
        test_id = f"{case.get('classname')}::{case.get('name')}"
        if case.find("failure") is not None or case.find("error") is not None:
            outcomes[test_id] = "failed"
        elif case.find("skipped") is not None:
            outcomes[test_id] = "skipped"
        else:
            outcomes[test_id] = "passed"
    return outcomes


def grade(repo: str, commit: str, tests: Path, setup: str | None = None, invalid: set[str] = frozenset()) -> dict:
    if not tests.is_dir():
        raise GradeError(f"no hidden tests at {tests}")
    tests_commit = _tests_commit(tests)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "work"
        _git("clone", "--quiet", "--no-checkout", repo, str(work))
        _git("checkout", "--quiet", "--detach", commit, cwd=work)
        sha = _git("rev-parse", "HEAD", cwd=work)
        if (work / HIDDEN).exists():
            raise GradeError(f"the commit already has {HIDDEN}/")
        shutil.copytree(tests, work / HIDDEN)
        if setup:
            done = subprocess.run(setup, shell=True, cwd=work, capture_output=True, text=True)
            if done.returncode != 0:
                raise GradeError(f"setup failed: {done.stderr.strip()[-2000:]}")
        report = Path(tmp) / "report.xml"
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", HIDDEN, f"--junitxml={report}"],
            cwd=work, capture_output=True, text=True)
        if not report.exists():
            raise GradeError(f"pytest wrote no report: {(done.stdout + done.stderr).strip()[-2000:]}")
        outcomes = _outcomes(report)
    unknown = invalid - outcomes.keys()
    if unknown:
        raise GradeError(f"invalid tests not found: {', '.join(sorted(unknown))}")
    counted = {t: o for t, o in outcomes.items() if t not in invalid}
    return {
        "commit_sha": sha,
        "tests_commit": tests_commit,
        "passed": sum(o == "passed" for o in counted.values()),
        "failed": sum(o == "failed" for o in counted.values()),
        "skipped": sum(o == "skipped" for o in counted.values()),
        "invalid": len(invalid),
        "results": [{"id": t, "outcome": "invalid" if t in invalid else o} for t, o in sorted(outcomes.items())],
    }


def _invalid(path: str | None) -> set[str]:
    if path is None:
        return set()
    lines = (line.split("#", 1)[0].strip() for line in Path(path).read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--tests", required=True, type=Path)
    parser.add_argument("--setup")
    parser.add_argument("--invalid")
    args = parser.parse_args(argv)
    try:
        result = grade(args.repo, args.commit, args.tests, args.setup, _invalid(args.invalid))
    except (GradeError, OSError) as exc:
        print(f"grade: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
