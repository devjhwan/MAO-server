"""Stand-ins for GitHub and the routine API."""

import httpx

from board.core import clock


class FakeGitHub:
    """Pull requests in memory, with the methods of board.flow.github.GitHub."""

    def __init__(self):
        self.prs, self.checks, self.files, self.calls = {}, {}, {}, []
        self.refuse_merge, self.down, self.ahead = False, False, 1
        self.said, self.diffs = [], {}
        self.branches, self.dispatched, self.runs, self.results, self.commented = set(), [], {}, {}, []
        self.committed = {}  # sha -> committer date; unknown commits cannot be read

    def open(self, head, base="staging", sha=None, **fields):
        n = len(self.prs) + 1
        self.prs[n] = {"number": n, "html_url": f"https://github.com/pr/{n}", "mergeable": True, "title": "Work", "body": "It works.", "state": "open", "draft": False,
                       "merged_at": None, "head": {"sha": sha or f"sha{n}", "ref": head}, "base": {"ref": base}, **fields}
        return self.prs[n]

    def find_pr(self, repo, head, base, state="all"):
        if self.down:
            raise httpx.ConnectError("down")
        found = [p for p in self.prs.values() if (p["head"]["ref"], p["base"]["ref"]) == (head, base)
                 and state in ("all", p["state"])]
        return found[-1] if found else None

    def get_pr(self, repo, number):
        return self.prs[number]

    def create_pr(self, repo, head, base, title, body):
        return self.open(head, base, title=title, body=body)

    def update_pr(self, repo, number, **fields):
        self.prs[number].update(fields)

    def merge_pr(self, repo, number, sha):
        self.calls.append(("merge", number, sha))
        if self.refuse_merge:
            raise httpx.HTTPStatusError("no", request=httpx.Request("PUT", "http://x"), response=httpx.Response(409))
        self.prs[number].update(merged_at="now", state="closed")

    def check(self, repo, sha, name):
        return self.checks.get(sha, "pending")

    def commit_time(self, repo, sha):
        if sha not in self.committed:
            raise httpx.HTTPStatusError("no", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
        return self.committed[sha]

    def changed_files(self, repo, number):
        return self.files.get(number, ["calc.py"])

    def comments(self, repo, number):
        return self.said

    def comment(self, repo, number, body):
        self.commented.append((repo, number, body))

    def branch_exists(self, repo, branch):
        return (repo, branch) in self.branches

    def delete_branch(self, repo, branch):
        self.calls.append(("delete", repo, branch))
        self.branches.discard((repo, branch))

    def dispatch(self, repo, workflow, ref, inputs):
        """Starts a run named like qa.yml names it, in progress until `finish`."""
        self.dispatched.append((repo, workflow, ref, inputs))
        name = f"QA {inputs['project']} {inputs['sha']}"
        n = len(self.dispatched)
        self.runs[name] = {"id": n, "status": "in_progress", "html_url": f"https://github.com/run/{n}",
                           "created_at": clock.now()}

    def finish(self, sha, passed=True, project="lab", **result):
        """The run of qa.yml on `sha` ends with this qa-result.json."""
        run = self.runs[f"QA {project} {sha}"]
        run["status"] = "completed"
        self.results[run["id"]] = {"project": project, "sha": sha, "passed": passed,
                                   "counts": {"passed": 1, "failed": 0 if passed else 1, "errors": 0, "skipped": 0},
                                   "failures": [] if passed else [{"test": "test_divide", "message": "1/0"}],
                                   "setup_error": None, **result}

    def find_run(self, repo, workflow, name):
        return self.runs.get(name)

    def read_artifact(self, repo, run_id, artifact, file):
        return self.results.get(run_id)

    def compare(self, repo, base, head):
        status, files = self.diffs.get((base, head), ("ahead", []))
        return {"status": status, "ahead_by": self.ahead,
                "files": [{"status": s, "filename": f} for s, f in files]}


class FakeRoutines:
    def __init__(self):
        self.fired, self.error = [], None

    def fire(self, routine_id, token, text):
        self.fired.append((routine_id, token, text))
        if self.error:
            raise self.error
        return "https://claude.ai/code/session"
