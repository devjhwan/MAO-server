"""The GitHub REST calls the flow needs, made as the repository owner's GitHub account."""

import io
import json
import zipfile

import httpx


class GitHub:
    def __init__(self, token: str | None, transport: httpx.BaseTransport | None = None) -> None:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "mao-server"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        # Redirects are followed for artifact downloads; httpx drops the token when leaving api.github.com.
        self._http = httpx.Client(base_url="https://api.github.com", headers=headers, timeout=30, transport=transport,
                                  follow_redirects=True)

    def _call(self, method: str, path: str, **kw):
        r = self._http.request(method, path, **kw)
        r.raise_for_status()
        return r.json() if r.content else None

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

    def commit_time(self, repo: str, sha: str) -> str:
        """The committer date of a commit."""
        return self._call("GET", f"/repos/{repo}/commits/{sha}")["commit"]["committer"]["date"]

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

    def compare(self, repo: str, base: str, head: str) -> dict:
        """`status` (identical, ahead, behind, diverged), `ahead_by` and at most 300 `files`."""
        return self._call("GET", f"/repos/{repo}/compare/{base}...{head}")

    def comment(self, repo: str, number: int, body: str) -> None:
        self._call("POST", f"/repos/{repo}/issues/{number}/comments", json={"body": body})

    def branch_exists(self, repo: str, branch: str) -> bool:
        try:
            self._call("GET", f"/repos/{repo}/branches/{branch}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return False
            raise
        return True

    def delete_branch(self, repo: str, branch: str) -> None:
        """Gone already (GitHub may delete merged branches itself) counts as deleted."""
        try:
            self._call("DELETE", f"/repos/{repo}/git/refs/heads/{branch}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404, 422):
                raise

    def dispatch(self, repo: str, workflow: str, ref: str, inputs: dict) -> None:
        self._call("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches", json={"ref": ref, "inputs": inputs})

    def find_run(self, repo: str, workflow: str, name: str) -> dict | None:
        """The newest run of a workflow started by hand whose run-name is `name`."""
        runs = self._call("GET", f"/repos/{repo}/actions/workflows/{workflow}/runs",
                          params={"event": "workflow_dispatch", "per_page": 100})["workflow_runs"]
        named = [r for r in runs if r["display_title"] == name]
        return max(named, key=lambda r: (r["created_at"], r["id"])) if named else None

    def read_artifact(self, repo: str, run_id: int, artifact: str, file: str) -> dict | None:
        """The JSON `file` in the artifact named `artifact` of a run; None if the run has no such artifact."""
        found = self._call("GET", f"/repos/{repo}/actions/runs/{run_id}/artifacts", params={"name": artifact})["artifacts"]
        found = [a for a in found if a["name"] == artifact and not a["expired"]]
        if not found:
            return None
        r = self._http.get(found[0]["archive_download_url"])
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            return json.loads(z.read(file))
