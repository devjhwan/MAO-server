"""Workflow, criterion and request models (docs/design/workflow-model.md 4-6)."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from board.core.fields import (
    AgentId, CommitSha, Criteria, CriterionText, Evidence, Intent, Interpretation, LeadRisks, ProjectId, Reason, RepoName, RepoPath,
    Branch, RequestText, ReviewNotes, SessionId, Title, WorkflowDepends, WorkflowGoal,
)
from board.core.models import Patch, Strict
from board.tasks.models import Task

WorkflowState = Literal[
    "draft", "awaiting_approval", "in_progress", "awaiting_human", "awaiting_verification", "done",
    "on_hold", "abandoned",
]
Action = Literal["submit", "start", "hold", "resume", "submit_verification", "abandon"]


class WorkflowRepoIn(Strict):
    repo: RepoName  # a repo of the workflow's project
    branch: Branch | None = None
    base: Branch | None = None


class WorkflowCreate(Strict):
    project_id: ProjectId
    title: Title
    intent: Intent  # the human's words, verbatim; never changes
    goal: WorkflowGoal = ""
    interpretation: Interpretation = ""
    small: bool = False  # small requests may start without the approval step
    depends: WorkflowDepends = []  # workflows that must be done first
    repos: list[WorkflowRepoIn] = Field(default=[], max_length=20)
    criteria: Criteria = []


class WorkflowPatch(Patch):
    NON_NULL = ("title", "goal", "interpretation", "small", "depends", "lead_risks")
    title: Title | None = None
    goal: WorkflowGoal | None = None
    interpretation: Interpretation | None = None
    small: bool | None = None
    depends: WorkflowDepends | None = None
    lead_risks: LeadRisks | None = None


class Transition(Strict):
    action: Action
    reason: Reason | None = None  # hold, abandon
    evidence: Evidence | None = None  # submit_verification: the integration review result
    reviewer: AgentId | None = None  # submit_verification: agent id of the integration reviewer


class LeadIn(Strict):
    session_id: SessionId


class CriteriaPut(Strict):
    criteria: Criteria


class Claim(Strict):
    evidence: Evidence


class Review(Strict):
    verdict: Literal["approve", "reject"]
    notes: ReviewNotes | None = None
    reviewer: AgentId  # agent id of the reviewer subagent (the id the Agent tool returned)


class RepoPatch(Strict):
    """Where the lead works on a workflow repo, recorded when its home folder is prepared."""
    branch: Branch
    base: Branch
    worktree: RepoPath | None = None


class RepoMerged(Strict):
    commit: CommitSha  # the base's tip after the merge
    base: Branch


class RepoAsk(Strict):
    name: RepoName
    path: RepoPath | None = None  # needed when the project does not have this repo yet
    default_branch: Branch | None = None


class CriterionChange(Strict):
    num: int | None = Field(default=None, ge=1)  # null = add
    text: CriterionText | None = None  # null = remove


class RequestCreate(Strict):
    kind: Literal["question", "repo", "criteria_change"]
    blocking: bool = False  # question only; repo never blocks, criteria_change always does
    task_id: str | None = None
    question: RequestText | None = None
    repo: RepoAsk | None = None
    changes: list[CriterionChange] | None = Field(default=None, min_length=1, max_length=14)
    reason: Reason | None = None  # criteria_change: why


class Resolve(Strict):
    decision: Literal["approve", "reject", "answer", "withdraw"]
    answer: RequestText | None = None
    verbatim: RequestText | None = None  # the human's own words when someone resolves for them


class Request(BaseModel):
    id: int
    workflow_id: str
    project_id: str
    task_id: str | None
    kind: str
    blocking: bool
    state: str
    payload: dict[str, Any]
    answer: str | None
    verbatim: str | None
    created_by: str | None
    resolved_by: str | None
    created_at: str
    resolved_at: str | None


class Criterion(BaseModel):
    num: int
    text: str
    state: str  # unmet | in_review | met | removed
    evidence: str
    review_notes: str
    rejected_count: int
    reviewed_by: str | None  # agent id of the reviewer behind the last verdict
    discussing: bool  # an open criteria_change request names it
    updated_at: str


class WorkflowRepo(BaseModel):
    repo: str
    branch: str | None
    base: str | None
    worktree: str | None
    merged_commit: str | None
    merged_at: str | None


class Risk(BaseModel):
    code: str
    count: int | None = None
    message: str


class Lead(BaseModel):
    session_id: str | None  # the app session (record_lead)
    hook_session_id: str | None  # the Claude Code session its hooks report; bound by the first heartbeat
    heartbeat_at: str | None


class Progress(BaseModel):
    met: int
    total: int


class WorkflowSummary(BaseModel):
    id: str
    project_id: str
    title: str
    goal: str
    intent: str
    interpretation: str
    state: WorkflowState
    small: bool
    legacy: bool
    held_from: str | None
    hold_reason: str | None
    abandon_reason: str | None
    depends: list[str]
    repos: list[WorkflowRepo]
    criteria: list[Criterion]
    progress: Progress
    task_counts: dict[str, int]  # task state -> count
    open_requests: list[Request]
    risks: list[Risk]
    lead_risks: list[str]
    lead: Lead
    version: int
    created_at: str
    updated_at: str
    started_at: str | None
    verify_requested_at: str | None
    done_at: str | None


class Workflow(WorkflowSummary):
    tasks: list[Task]  # in execution order
