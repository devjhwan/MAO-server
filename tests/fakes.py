"""Stand-ins for GitHub and the routine API."""

import httpx


class FakeGitHub:
    """Pull requests in memory, with the methods of board.flow.github.GitHub."""

    def __init__(self):
        self.prs, self.checks, self.files, self.calls = {}, {}, {}, []
        self.refuse_merge, self.down, self.ahead = False, False, 1
        self.said, self.diffs = [], {}
        self.invitations, self.accepted = [], []

    def open(self, head, base="staging", sha=None, **fields):
        n = len(self.prs) + 1
        self.prs[n] = {"number": n, "title": "Work", "body": "It works.", "state": "open", "draft": False,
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

    def changed_files(self, repo, number):
        return self.files.get(number, ["calc.py"])

    def comments(self, repo, number):
        return self.said

    def accept_invitations(self, repos):
        found = [r for r in self.invitations if r.lower() in repos]
        self.invitations = [r for r in self.invitations if r not in found]
        self.accepted += found
        return found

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
