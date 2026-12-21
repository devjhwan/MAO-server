"""What a cloud session is told."""

import json
import sqlite3

from board.core import config
from board.flow.qa import branch as qa_branch
from board.flow.qa import done_line, failure_lines

STUCK = "[stuck]"


def _criteria(job: dict) -> str:
    return "\n".join(f"{i}. {c}" for i, c in enumerate(job["criteria"], 1))


def _attach(repo: str) -> str:
    return (f"- If `{repo}` is not in your working folder, attach it with the `add_repo` tool "
            f"(owner and repo from `{repo}`, access `push`), then clone it as the tool says.")


def gets_qa(job: dict, project: dict) -> bool:
    return project["qa"] and not job["light"]


def _watch(job: dict, project: dict) -> str:
    if not gets_qa(job, project):
        return "- Keep watching the pull request until it is merged."
    return f"""- Keep watching the pull request until it is merged. Once CI passes, a QA session checks it. QA tests live in
  the QA repository `{config.QA_REPO}`, not in this project. The server runs them on every new commit of the pull
  request after the QA session is done and comments the result on the pull request. A failed QA result arrives as such
  a comment: fix the code and push again. To see why a test fails, you may check out the branch `{qa_branch(job)}` of
  `{config.QA_REPO}` and run this project's QA tests yourself, as its README says. Never change the QA repository.
  If you conclude that a failing QA test is wrong (it contradicts the request, or fails for reasons outside the code)
  and the code is right, comment on the pull request with the first line exactly `MAO-QA-DISPUTE <commit>`, where
  <commit> is the 40-character head commit the failed QA result is about, then which test fails and why it is wrong.
  Then push nothing for that failure and keep watching. Never post this line to avoid fixing your own code."""


def job_text(job: dict, project: dict, branch: str) -> str:
    staging = project["staging_branch"]
    return f"""Job {job['id']} for {project['repo']}: {job['title']}

## Request
{job['request']}

## Done when
{_criteria(job)}

## How to work
- Nobody can answer questions. Decide from the request and the code.
{_attach(project['repo'])} If that fails, stop and say why in your final message.
- Branch `{branch}` from the latest `{staging}` and push only to that branch.
- Implement the request. Then clean up: no dead code, no needless tests, no leftovers of what you replaced.
- Write unit tests only for the functions and modules you changed or added. Integration and regression tests across
  features are the job of a QA session that checks your pull request after CI passes.
- Run the tests, then open a pull request into `{staging}`. Keep it a draft until every condition above is met.
- In the PR body, say for each condition how you know it is met (command and result). Do not claim what you did not check.
- If CI fails, fix the code in this session and push again. Never weaken or delete a test to make it pass.
{_watch(job, project)}
- Do not change anything under `.github/` unless the request asks for it.
- Never merge a pull request and never push to `{staging}` or `{project['main_branch']}`. The server merges when CI passes.
- If you cannot finish, undo your changes, push an empty commit if the branch has none, and open the pull request
  with a title starting `{STUCK}` and the reason in the body.
"""


def _qa_head(job: dict, project: dict, pr: dict, what: str) -> str:
    return f"""{what} of job {job['id']} of {project['repo']}: pull request #{pr['number']}, branch `{pr['head']['ref']}`, commit {pr['head']['sha']}"""


def _qa_request(job: dict) -> str:
    return f"""## Request
{job['request']}

## It claims that
{_criteria(job)}"""


def _qa_attach(project: dict) -> str:
    return f"""- Nobody can answer questions.
{_attach(project['repo'])}
{_attach(config.QA_REPO)}
  If either fails, stop and say why in your final message."""


def _qa_tests(project: dict, branch: str) -> str:
    qa_repo = config.QA_REPO
    return f"""## Tests
- Write the tests you checked it with in `{qa_repo}`, on a branch `{branch}` made from its `main`, the way its README
  says. This project's tests are in `projects/{project['id']}/`. If that folder does not exist yet, create it in
  your branch the way the README describes adding a project.
- New tests are TypeScript Playwright Test specs, written the way the README says. Add no new pytest tests; existing
  pytest tests may still be changed as below.
- For a change to a screen, test the affected screens in phone and desktop using the project's fixtures, and add
  fixture states when the change needs them.
- For what is broken, write tests that fail because of it, each for the reason you mean. For the rest, write the
  regression, integration and security tests worth keeping; they must pass. Do not write tests that overlap existing ones.
- Change an existing test only when the request deliberately changes the behaviour it tests, and then say in your
  comment which test and why. You may change the shared code in `lib/` and `conftest.py`.
- Tests never read or write the project's database or data files directly. Check behaviour only through the
  project's running interface (HTTP API, pages, command line).
- Do not hard-code values that change as the project evolves, such as a schema version or a count of tables; check
  behaviour instead.
- Do not build fake servers or other stand-ins for external services the project calls. Behaviour that depends on an
  external service is left to the project's own unit tests; do not test it in QA.
- Run only the tests you wrote, not the whole suite. Push `{branch}` to `{qa_repo}`. If no test is worth keeping, push
  nothing."""


def _qa_done(project: dict, pr: dict, key: str, what: str) -> str:
    return f"""## When you are done
Comment on pull request #{pr['number']} of `{project['repo']}`. The first line must be exactly this, with the full id of
the commit you looked at, followed by {what}:

{done_line(key, pr['head']['sha'])}

Then you are done. Do not watch the pull request and do not react to anything that happens on it later: the server runs
your tests on it and the other session fixes what they find.
"""


def qa_text(job: dict, project: dict, pr: dict, key: str) -> str:
    sha, branch = pr["head"]["sha"], qa_branch(job)
    return f"""{_qa_head(job, project, pr, "QA")}

Another session implemented the request below with unit tests of what it changed, and they pass. As the QA session,
find out whether it is wrong anyway and whether it harmed anything else, and keep the tests you checked it with in the
QA repository `{config.QA_REPO}`.

{_qa_request(job)}

## How to work
{_qa_attach(project)}
- Check out commit {sha} of `{project['repo']}`. First run its full test suite.
- Start the project and check the change by running it:
  - the request and every claim: edge cases, unusual order, repetition, two things at the same time, failures half way;
  - regression: features that worked before the change still work;
  - integration: the change works together with the other features;
  - security: wrong input, permissions, data exposed to those who should not see it.
- Something is broken only if it contradicts the request or a claim, harms what worked before, or is plainly a bug to
  any reasonable user. Style, taste and requirements nobody stated do not count.
- Do not fix the code, push nothing to `{project['repo']}`, and never merge or close the pull request.

{_qa_tests(project, branch)}

{_qa_done(project, pr, key, "what you tested and what you found broken")}"""


def qa_fix_text(job: dict, project: dict, pr: dict, key: str, check: sqlite3.Row) -> str:
    """For a QA session that fixes the tests a person judged wrong in a failed qa.yml check (a qa_checks row)."""
    sha, branch = pr["head"]["sha"], qa_branch(job)
    failed = "\n".join(failure_lines(json.loads(check["result"])))
    reason = "\n".join(f"> {line}" for line in check["judgement_reason"].splitlines())
    return f"""{_qa_head(job, project, pr, "QA test fix")}

A QA session checked the request below with tests in the QA repository `{config.QA_REPO}`. On commit {sha} these
tests failed:

{failed}

A person checked them and judged them wrong, for this reason:

{reason}

{_qa_request(job)}

## How to work
{_qa_attach(project)}
- Check out commit {sha} of `{project['repo']}` and the branch `{branch}` of `{config.QA_REPO}` (make it from `main`
  if it does not exist).
- Fix only these tests on `{branch}` so they test the request correctly. Keep every other test, and every rule of the
  QA session below. Run the tests you fixed against commit {sha}.
- Do not fix the code, push nothing to `{project['repo']}`, and never merge or close the pull request.

{_qa_tests(project, branch)}

{_qa_done(project, pr, key, "which tests you fixed and how")}"""
