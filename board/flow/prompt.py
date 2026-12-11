"""What a cloud session is told."""

STUCK = "[stuck]"


def _criteria(job: dict) -> str:
    return "\n".join(f"{i}. {c}" for i, c in enumerate(job["criteria"], 1))


def _attach(project: dict) -> str:
    repo = project["repo"]
    return (f"- If `{repo}` is not in your working folder, attach it with the `add_repo` tool "
            f"(owner and repo from `{repo}`, access `push`), then clone it as the tool says.")


def job_text(job: dict, project: dict, branch: str) -> str:
    staging = project["staging_branch"]
    return f"""Job {job['id']} for {project['repo']}: {job['title']}

## Request
{job['request']}

## Done when
{_criteria(job)}

## How to work
- Nobody can answer questions. Decide from the request and the code.
{_attach(project)} If that fails, stop and say why in your final message.
- Branch `{branch}` from the latest `{staging}` and push only to that branch.
- Implement the request. Then clean up: no dead code, no needless tests, no leftovers of what you replaced.
- Write unit tests only for the functions and modules you changed or added. Integration and regression tests across
  features are the job of a QA session that checks your pull request after CI passes.
- Run the tests, then open a pull request into `{staging}`. Keep it a draft until every condition above is met.
- In the PR body, say for each condition how you know it is met (command and result). Do not claim what you did not check.
- If CI fails, fix the code in this session and push again. Never weaken or delete a test to make it pass.
- Keep watching the pull request until it is merged. The QA session may push failing tests to your branch to show
  that something is broken. Pull them and fix the code. Never change those test files; if one contradicts the request,
  say so in a comment on the pull request. It may also push tests that pass; leave those as they are.
- Do not change anything under `.github/` unless the request asks for it.
- Never merge a pull request and never push to `{staging}` or `{project['main_branch']}`. The server merges when CI passes.
- If you cannot finish, undo your changes, push an empty commit if the branch has none, and open the pull request
  with a title starting `{STUCK}` and the reason in the body.
"""


def qa_text(job: dict, project: dict, pr: dict, key: str) -> str:
    sha, branch = pr["head"]["sha"], pr["head"]["ref"]
    return f"""QA of job {job['id']} of {project['repo']}: pull request #{pr['number']}, branch `{branch}`, commit {sha}

Another session implemented the request below with unit tests of what it changed, and they pass. As the QA session,
find out whether it is wrong anyway and whether it harmed anything else.

## Request
{job['request']}

## It claims that
{_criteria(job)}

## How to work
- Nobody can answer questions.
{_attach(project)} If that fails, stop and say why in your final message.
- Check out commit {sha} of that branch.
- First run the repository's full test suite.
- Then read the change and check it by running it:
  - the request and every claim: edge cases, unusual order, repetition, two things at the same time, failures half way;
  - regression: features that worked before the change still work;
  - integration: the change works together with the other features;
  - security: wrong input, permissions, data exposed to those who should not see it.
- Something is broken only if it contradicts the request or a claim, harms what worked before, or is plainly a bug to
  any reasonable user. Style, taste and requirements nobody stated do not count.
- Do not fix the code, do not change existing files, and never merge or close the pull request.
- Tests you write go in new files named after the behaviour they test, the way the project's tests are written so that
  CI runs them. Do not write tests that overlap existing tests.

If it is broken: write tests that fail because of it. No tests for things that work. Run them and make sure each fails
for the reason you mean. Push them as one commit to `{branch}`, then comment on the pull request. The first line of the
comment must be exactly this, with the full id of your commit, followed by what is broken and why:

{verdict_line(key, "BROKEN", "<commit id>")}

If nothing is broken: write the regression, integration and security tests you checked that are worth keeping. Run
them and make sure they pass. Push them as one commit to `{branch}` that only adds new files, then comment on the pull
request with exactly this first line, with the full id of your commit, followed by what you checked:

{verdict_line(key, "HELD", "<commit id>")}

If nothing is broken and no test is worth adding: push nothing, and comment with exactly this first line, followed by
what you checked:

{verdict_line(key, "HELD", sha)}

Then you are done. Do not watch the pull request and do not react to anything that happens on it later: the other
session does that.
"""


def verdict_line(key: str, verdict: str, sha: str) -> str:
    return f"MAO-QA {key} {verdict} {sha}"
