"""MCP endpoint (Streamable HTTP, stateless) so that an ordinary Claude can hand work over.

Only what the tools need of the protocol: initialize, ping, tools/list, tools/call.
"""

import json
from typing import Annotated, Callable

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, ValidationError

from board.core import etag
from board.core.errors import ApiError
from board.core.models import Strict
from board.issues import service as issues
from board.issues.models import IssueClose, IssueCreate, IssuePatch, IssueQuery, JobIssue
from board.jobs import service as jobs
from board.jobs.models import JobAmend, JobCreate, JobQuery, JobRevise, QAJudgement
from board.measures import service as measures
from board.measures.models import GradeRecord, NoteCreate, Reason, StatsQuery, UsageRecord
from board.projects.service import list_projects

router = APIRouter()
VERSIONS = ("2025-06-18", "2025-03-26")

ASK_FIRST = (
    "Before registering, work out which choices the request leaves open that would change how the result behaves: "
    "inputs, edge cases, errors, scope. If there is any, do not pick for the user: ask all of them in one message, "
    "with your suggestion for each, and wait for the answer. The session that does the job cannot ask. "
    "Do not ask what the code or the conversation already answers; if nothing is open, register right away."
)
INSTRUCTIONS = (
    "MAO-server has Claude cloud sessions do development work. When the user asks to hand work over, register a job "
    f"instead of doing the work yourself. {ASK_FIRST} A finished job is on the staging branch; the user releases it "
    "by merging the release pull request. When the user wants a job on staging changed, use request_revision rather "
    "than register_job."
)


class _Nothing(Strict):
    pass


class _JobId(Strict):
    job_id: int


class _Revise(JobRevise):
    job_id: Annotated[int, Field(description="The job on staging to change")]


IfMatch = Annotated[str | None, Field(description=(
    "The etag of get_job/get_issue as read; refused, changing nothing, if the item has changed since"))]


class _Amend(JobAmend):
    job_id: Annotated[int, Field(description=(
        "The job to change: queued, running, checking or failed; for the summary alone also staged or released"))]
    if_match: IfMatch = None


class _JobReason(Reason):
    job_id: int


class _Judgement(QAJudgement):
    job_id: int


class _Note(NoteCreate):
    job_id: int


class _Grade(GradeRecord):
    job_id: int


class _Usage(UsageRecord):
    run_id: Annotated[int, Field(description="A run of get_job: one cloud session")]


class _IssueId(Strict):
    issue_id: int


class _IssuePatch(IssuePatch):
    issue_id: int
    if_match: IfMatch = None


class _IssueClose(IssueClose):
    issue_id: int


class _JobIssue(JobIssue):
    job_id: int


class _Project(Strict):
    project_id: str


MEASURE = "For measuring; use it when measuring or when the user reports what it records."


def _without(args: BaseModel, key: str, model: type[BaseModel]) -> BaseModel:
    """`args` without `key`, for `model`; `if_match` is checked before, never passed on."""
    return model(**args.model_dump(exclude={key, "if_match"}, exclude_unset=True))


def _with_etag(details: dict) -> dict:
    """`etag` is the ETag header GET of the same item answers with."""
    return {**details, "etag": etag.of(details)}


def _amend(c, a: _Amend) -> dict:
    etag.check_match(a.if_match, jobs.get_details(c, a.job_id))
    return jobs.amend_job(c, a.job_id, _without(a, "job_id", JobAmend))


def _update_issue(c, a: _IssuePatch) -> dict:
    etag.check_match(a.if_match, issues.get_details(c, a.issue_id))
    return issues.update_issue(c, a.issue_id, _without(a, "issue_id", IssuePatch))


# name -> (description, argument model, changes something, function)
TOOLS: dict[str, tuple[str, type[BaseModel], bool, Callable]] = {
    "list_projects": ("Projects that jobs can be registered for.", _Nothing, False, lambda c, a: list_projects(c)),
    "register_job": (f"Hand a piece of development work to a cloud session. {ASK_FIRST}", JobCreate, True, jobs.create_job),
    "request_revision": (
        ("Change a job that is already on staging: the result works, but the user wants it different. Queues a new job "
         f"that is given the original request, conditions and pull request, so describe only what changes. {ASK_FIRST}"),
        _Revise, True,
        lambda c, a: jobs.revise_job(c, a.job_id, _without(a, "job_id", JobRevise))),
    "amend_job": (
        ("Correct the request and/or criteria of a job that is not on staging yet (queued, running, checking or failed), "
         "or its summary, which may also be changed alone on a staged or released job; what is not given stays and \"\" "
         "clears the summary. Sessions started afterwards get the new text, but a session already running keeps "
         "the old text: tell it about the change yourself with send_message. Give if_match the etag of get_job to "
         "refuse the change if the job changed since you read it."),
        _Amend, True, _amend),
    "search_jobs": ("List or search current and past jobs, newest first, a page at a time.", JobQuery, False, jobs.list_jobs),
    "get_job": (("One job with its sessions, pull requests, results and history (events, oldest first: item_type, "
                 "item_id, action, detail, actor (a token name, or system for the server), at), and its etag for "
                 "amend_job's if_match."),
                _JobId, False, lambda c, a: _with_etag(jobs.get_details(c, a.job_id))),
    "cancel_job": (("Cancel a job that is not on staging yet: queued, running, checking or failed. Its cloud session "
                    "is not stopped, but its work is not used."),
                   _JobReason, True, lambda c, a: jobs.cancel_job(c, a.job_id, a.reason)),
    "retry_job": ("Put a failed or cancelled job back in the queue.", _JobReason, True,
                  lambda c, a: jobs.retry_job(c, a.job_id, a.reason)),
    "retry_qa_check": (("Run qa.yml again on the head of a checking job's pull request whose QA check ended in an error "
                        "(qa.yml could not be started, its run was not found or its result could not be read), after "
                        "the cause was fixed. Not for QA tests that failed. No new QA session is started."),
                       _JobReason, True, lambda c, a: jobs.retry_qa_check(c, a.job_id, a.reason)),
    "judge_qa_test": (("Judge the QA tests that failed on the head of a checking job's pull request, while it waits for a "
                       "fix or is stopped because the implement session disputes a test. wrong true: a new QA session "
                       "fixes only those tests on the QA branch, then qa.yml runs again on the same commit. wrong false: "
                       "the server comments on the pull request that the tests are right and the code must be fixed. "
                       "Either way a dispute of that commit no longer stops the job; job_results counts it in "
                       "interventions.qa_judged."),
                      _Judgement, True, lambda c, a: jobs.judge_qa_test(c, a.job_id, _without(a, "job_id", QAJudgement))),
    "record_resume": (("Record that a session of a running or checking job, stopped by the Claude usage limit, was "
                       "told to continue. The job's state does not change; job_results counts it in automatic.resumed."),
                      _JobReason, True, lambda c, a: jobs.record_resume(c, a.job_id, a.reason)),
    "add_note": (f"Record what was found out about a job: an intervention, a bug found after staging, what a failed QA "
                 f"test turned out to be, or about its hidden tests. A verdict note on a QA run classifies one test "
                 f"(`test`) that failed in the run's first qa.yml check; note it again to change its class, and "
                 f"job_results uses the latest. {MEASURE}", _Note, True,
                 lambda c, a: measures.add_note(c, a.job_id, _without(a, "job_id", NoteCreate))),
    "add_grade": (f"Record the result of running the hidden tests on a commit of a job. {MEASURE}", _Grade, True,
                  lambda c, a: measures.add_grade(c, a.job_id, _without(a, "job_id", GradeRecord))),
    "record_usage": (f"Record the tokens and cost of one cloud session, read from its log. {MEASURE}", _Usage, True,
                     lambda c, a: measures.record_usage(c, a.run_id, _without(a, "run_id", UsageRecord))),
    "create_issue": (("Record a piece of work still to do (a problem, an improvement, an idea), so that a later "
                      "session can see what is left. Register jobs for it with register_job's issue_id. Split a large "
                      "issue into child issues with parent_id; the parent must be open."),
                     IssueCreate, True, issues.create_issue),
    "list_issues": ("List or search issues, newest first, a page at a time; parent_id lists the children of an issue, "
                    "top_level only issues without a parent.", IssueQuery, False, issues.list_issues),
    "get_issue": (("One issue with the jobs linked to it, its direct child issues, its history (events, oldest first: "
                   "its own (created, edited, parent_changed, projects_changed, closed, reopened) and its jobs' "
                   "queued, staged, released, failed, cancelled and stops for a person to merge; each with item_type, "
                   "item_id, action, detail, actor (a token name, or system for the server), at), and its etag for "
                   "update_issue's if_match."), _IssueId, False, lambda c, a: _with_etag(issues.get_details(c, a.issue_id))),
    "update_issue": (("Change the title, body, projects or parent of an issue; what is not given stays. A new parent "
                      "takes the issue's whole subtree along; parent_id null makes it a top-level issue. To append to "
                      "the body, read it with get_issue and give its etag as if_match, so that a change made meanwhile "
                      "is refused rather than overwritten."), _IssuePatch, True, _update_issue),
    "close_issue": ("Close an issue: its work was done, or it is no longer needed. Not while a linked job is queued or "
                    "in progress, nor while a child issue is open.", _IssueClose, True,
                    lambda c, a: issues.close_issue(c, a.issue_id, _without(a, "issue_id", IssueClose))),
    "reopen_issue": ("Open a closed issue again. Not while its parent is closed.", _IssueId, True, lambda c, a: issues.reopen_issue(c, a.issue_id)),
    "set_job_issue": ("Link a job to an issue, or unlink it with issue_id null.", _JobIssue, True,
                      lambda c, a: jobs.set_issue(c, a.job_id, a.issue_id)),
    "job_results": (("One row of measurement results per job of a project: times, QA verdicts with each failed test "
                     "of a QA run's first check and its class (reduced bugs are those classed real), interventions, "
                     "usage, grades."),
                    _Project, False, lambda c, a: measures.results(c, a.project_id)),
    "get_stats": (("Totals per day (last 30), week (last 12, from Monday) or month (last 12) in Europe/Madrid time, "
                   "oldest first, the last being the current one, and over the whole period: jobs registered "
                   "(by created_at) and released (when released), the job_results minutes of the jobs that reached "
                   "staging then, and the tokens and cost of the sessions started then, implement and qa (break "
                   "sessions count as qa; unrecorded usage as 0). Of one project or all."),
                  StatsQuery, False, lambda c, a: measures.stats(c, a.unit, a.project_id)),
}


def _call_tool(request: Request, params: dict) -> dict:
    _, model, changes, run = TOOLS[params["name"]]
    try:
        args = model.model_validate(params.get("arguments") or {})
        with request.app.state.db.transaction(write=changes) as conn:
            result = run(conn, args)
    except (ApiError, ValidationError) as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    if changes:
        request.app.state.worker.wake()
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}


def _initialize(request: Request, params: dict) -> dict:
    asked = params.get("protocolVersion")
    return {
        "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "mao-server", "version": request.app.version},
        "instructions": INSTRUCTIONS,
    }


def _list_tools() -> dict:
    return {"tools": [
        {"name": name, "description": text, "inputSchema": model.model_json_schema(),
         "annotations": {"readOnlyHint": not changes}}
        for name, (text, model, changes, _) in TOOLS.items()
    ]}


def _error(id_, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


@router.post("/mcp")
def mcp(request: Request, message: dict):
    if "id" not in message:
        return Response(status_code=202)  # a notification
    id_, method, params = message["id"], message.get("method"), message.get("params") or {}
    if not isinstance(params, dict):
        return _error(id_, -32602, "params must be an object")
    if method == "initialize":
        result = _initialize(request, params)
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = _list_tools()
    elif method == "tools/call":
        if params.get("name") not in TOOLS:
            return _error(id_, -32602, f"unknown tool {params.get('name')}")
        result = _call_tool(request, params)
    else:
        return _error(id_, -32601, f"unknown method {method}")
    return {"jsonrpc": "2.0", "id": id_, "result": result}
