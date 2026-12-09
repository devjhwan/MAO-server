"""The GitHub REST calls the flow needs, made as the Claude GitHub account."""

import httpx


class GitHub:
    def __init__(self, token: str | None, transport: httpx.BaseTransport | None = None) -> None:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "mao-server"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx.Client(base_url="https://api.github.com", headers=headers, timeout=30, transport=transport)

    def _call(self, method: str, path: str, **kw):
        r = self._http.request(method, path, **kw)
        r.raise_for_status()
        return r.json()

    def find_pr(self, repo: str, head: str, base: str, state: str = "all") -> dict | None:
        """The newest PR from a branch of this repository (never of a fork)."""
        owner = repo.split("/")[0]
        prs = self._call("GET", f"/repos/{repo}/pulls",
                         params={"head": f"{owner}:{head}", "base": base, "state": state, "per_page": 1})
        return prs[0] if prs else None

    def get_pr(self, repo: str, number: int) -> dict:
        return self._call("GET", f"/repos/{repo}/pulls/{number}")

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str) -> dict:
        return self._call("POST", f"/repos/{repo}/pulls", json={"head": head, "base": base, "title": title, "body": body})

    def update_pr(self, repo: str, number: int, **fields) -> None:
        self._call("PATCH", f"/repos/{repo}/pulls/{number}", json=fields)

    def merge_pr(self, repo: str, number: int, sha: str) -> None:
        """Merge exactly `sha`: GitHub refuses if the PR has moved on since it was checked."""
        self._call("PUT", f"/repos/{repo}/pulls/{number}/merge", json={"sha": sha, "merge_method": "merge"})

    def check(self, repo: str, sha: str, name: str) -> str:
        """"success", "failure" or "pending" for a GitHub Actions job on a commit."""
        runs = self._call("GET", f"/repos/{repo}/commits/{sha}/check-runs",
                          params={"check_name": name, "filter": "latest", "per_page": 100})["check_runs"]
        runs = [r for r in runs if r["app"]["slug"] == "github-actions"]
        if not runs or any(r["status"] != "completed" for r in runs):
            return "pending"
        return "success" if all(r["conclusion"] == "success" for r in runs) else "failure"

    def changed_files(self, repo: str, number: int) -> list[str]:
        """Every path a PR touches, including the old path of a renamed file."""
        out: list[str] = []
        for page in range(1, 31):  # GitHub lists at most 3000 files
            files = self._call("GET", f"/repos/{repo}/pulls/{number}/files", params={"per_page": 100, "page": page})
            for f in files:
                out += [f["filename"], *([f["previous_filename"]] if f.get("previous_filename") else [])]
            if len(files) < 100:
                return out
        raise RuntimeError("the PR changes too many files to check")

    def comments(self, repo: str, number: int) -> list[str]:
        out: list[str] = []
        for page in range(1, 11):
            found = self._call("GET", f"/repos/{repo}/issues/{number}/comments", params={"per_page": 100, "page": page})
            out += [c["body"] or "" for c in found]
            if len(found) < 100:
                break
        return out

    def accept_invitations(self, repos: set[str]) -> list[str]:
        """Accept the pending invitations to these repositories (owner/name, lowercase). Returns the accepted ones."""
        accepted = []
        for invitation in self._call("GET", "/user/repository_invitations", params={"per_page": 100}):
            repo = invitation["repository"]["full_name"].lower()
            if repo in repos:
                self._http.request("PATCH", f"/user/repository_invitations/{invitation['id']}").raise_for_status()
                accepted.append(repo)
        return accepted

    def compare(self, repo: str, base: str, head: str) -> dict:
        """`status` (identical, ahead, behind, diverged), `ahead_by` and at most 300 `files`."""
        return self._call("GET", f"/repos/{repo}/compare/{base}...{head}")
