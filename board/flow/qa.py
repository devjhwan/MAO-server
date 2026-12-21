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
    """The server must not decide this alone. `stage`: where the job stops."""

    def __init__(self, reason: str, stage: str = "merge") -> None:
        super().__init__(reason)
        self.stage = stage


class Done(NamedTuple):
    sha: str
    text: str


def done_line(key: str, sha: str) -> str:
    return f"MAO-QA {key} DONE {sha}"


def find_done(comments: list[str], key: str) -> Done | None:
    for text in comments:
        m = re.fullmatch(done_line(key, "([0-9a-f]{40})"), _first_line(text))
        if m:
            return Done(m[1], text)
    return None


def _first_line(text: str) -> str:
    return text.strip().partition("\n")[0].strip()


def dispute_line(sha: str) -> str:
    return f"MAO-QA-DISPUTE {sha}"


def find_dispute(comments: list[str], sha: str) -> bool:
    """Whether a comment says that a QA test failing on `sha` is wrong. No key: it only stops the job for a person."""
    return re.fullmatch("[0-9a-f]{40}", sha) is not None and any(_first_line(t) == dispute_line(sha) for t in comments)


def judged_line(sha: str) -> str:
    return f"MAO-QA-JUDGED {sha} right"


def judged_comment(sha: str, reason: str) -> str:
    return f"{judged_line(sha)}\n\nA person checked the failing QA tests: they are right. Fix the code.\n\n{reason}"


def find_judged(comments: list[str], sha: str) -> bool:
    """Whether the server already told the implement session that the QA tests failing on `sha` are right."""
    return any(_first_line(t) == judged_line(sha) for t in comments)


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


def failure_lines(result: dict) -> list[str]:
    """What failed in a qa-result.json: the setup error, then one line per failed test with its message."""
    lines = []
    if result.get("setup_error"):
        lines.append(f"The project could not be started: {result['setup_error']}")
    for failure in result.get("failures", []):
        failure = failure if isinstance(failure, dict) else {"test": str(failure)}
        lines.append(f"- `{failure.get('test', '?')}`: {failure.get('message', '')}")
    return lines


def result_comment(result: dict, url: str) -> str:
    sha = result["sha"]
    if result["passed"]:
        return f"QA passed on {sha}.\n\nRun: {url}"
    text = "\n".join([f"QA failed on {sha}.", "", f"Run: {url}", "", *failure_lines(result)])
    return text if len(text) <= MAX_COMMENT else text[:MAX_COMMENT] + "\n[...]"
