"""QA of a pull request in the QA repository.

A `qa` session looks at one commit, writes its tests to the branch `qa/job-<id>` of the QA repository and comments
`MAO-QA <key> DONE <commit>` with the secret key only it was given. The verdict is not that comment but the result
of qa.yml, which the QA repository runs on a commit of the project with the session's tests.
"""

import re
from typing import NamedTuple

WORKFLOW = "qa.yml"
ARTIFACT, RESULT = "qa-result", "qa-result.json"
MAX_COMMENT = 60000  # GitHub takes at most 65536 characters


class NeedsPerson(Exception):
    """The server must not decide this alone."""


class Done(NamedTuple):
    sha: str
    text: str


def done_line(key: str, sha: str) -> str:
    return f"MAO-QA {key} DONE {sha}"


def find_done(comments: list[str], key: str) -> Done | None:
    for text in comments:
        first = text.strip().partition("\n")[0].strip()
        m = re.fullmatch(done_line(key, "([0-9a-f]{40})"), first)
        if m:
            return Done(m[1], text)
    return None


def branch(job: dict) -> str:
    return f"qa/job-{job['id']}"


def run_name(project: dict, sha: str) -> str:
    return f"QA {project['id']} {sha}"


def check_result(result, project: dict, sha: str) -> bool:
    """`passed` of a qa-result.json, after making sure it is about this project and commit."""
    if not isinstance(result, dict) or (result.get("project"), result.get("sha")) != (project["id"], sha):
        raise ValueError(f"{RESULT} is not about {project['id']} {sha}")
    if not isinstance(result.get("passed"), bool) or not isinstance(result.get("failures", []), list):
        raise ValueError(f"{RESULT} does not say whether it passed")
    return result["passed"]


def result_comment(result: dict, url: str) -> str:
    sha = result["sha"]
    if result["passed"]:
        return f"QA passed on {sha}.\n\nRun: {url}"
    lines = [f"QA failed on {sha}.", "", f"Run: {url}", ""]
    if result.get("setup_error"):
        lines.append(f"The project could not be started: {result['setup_error']}")
    for failure in result.get("failures", []):
        failure = failure if isinstance(failure, dict) else {"test": str(failure)}
        lines.append(f"- `{failure.get('test', '?')}`: {failure.get('message', '')}")
    text = "\n".join(lines)
    return text if len(text) <= MAX_COMMENT else text[:MAX_COMMENT] + "\n[...]"
