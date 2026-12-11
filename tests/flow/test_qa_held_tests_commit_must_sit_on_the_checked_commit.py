"""HELD with a tests commit merges only that one commit on top of the commit the QA session checked.

While a QA session checks commit A, the implement session pushes Y on top of A that only adds a new file (a new
module). The QA session then pushes its tests as X on top of Y and names X. X did not add its files to A: Y, which
no QA session ever looked at, sits between them. Merging X would put unchecked code on staging, which before this
change could never happen after HELD (the head had to be exactly the checked commit).
"""

import re

A, Y, X = "a" * 40, "e" * 40, "f" * 40


def test_held_tests_commit_on_top_of_an_unchecked_commit_is_not_merged(add, engine, github, routines, job):
    job_id = add(light=False)
    engine.tick()  # the implement session starts
    pr = github.open("claude/job-1-1", sha=A)
    for sha in (A, Y, X):
        github.checks[sha] = "success"
    engine.tick()  # the QA session starts on A
    key = re.findall(r"MAO-QA (\w+) HELD", routines.fired[-1][2])[0]

    def compare(repo, base, head):
        if (base, head) == (A, X):  # two commits: Y (implement, a new module) and X (QA, a new test)
            return {"status": "ahead", "ahead_by": 2, "total_commits": 2,
                    "commits": [{"sha": Y, "parents": [{"sha": A}]}, {"sha": X, "parents": [{"sha": Y}]}],
                    "files": [{"status": "added", "filename": "fast_divide.py"},
                              {"status": "added", "filename": "tests/test_divide_regression.py"}]}
        if (base, head) == (Y, X):
            return {"status": "ahead", "ahead_by": 1, "total_commits": 1,
                    "commits": [{"sha": X, "parents": [{"sha": Y}]}],
                    "files": [{"status": "added", "filename": "tests/test_divide_regression.py"}]}
        return {"status": "ahead", "ahead_by": 1, "total_commits": 1, "commits": [], "files": []}
    github.compare = compare

    pr["head"]["sha"] = X
    github.said.append(f"MAO-QA {key} HELD {X}\n\nRegression tests added")
    engine.tick()

    assert job(job_id)["state"] != "staged" and not github.calls, (
        "merged commit Y, which no QA session checked, because the tests commit was counted against A as a range")
