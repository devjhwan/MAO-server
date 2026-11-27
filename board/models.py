"""API request/response models. Field types and limits live in app/fields.py."""

from enum import Enum
from typing import Annotated, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from board import config

from board.fields import (
    AcceptanceCriteria, Artifacts, Assignee, Branch, Constraints, Context, Conventions, Depends, Goal,
    InputFiles, LeaseSeconds, ProjectContext, ProjectId, ProjectName, RepoPath, ReviewNotes,
    SetupCommands, TestCommand,
)


class Status(str, Enum):
    WAITING = "WAITING"  # not started, waiting on dependencies (automatic)
    TODO = "TODO"
    IN_PROGRESS = "IN_PROGRESS"
    REVIEW = "REVIEW"  # work finished, waiting for (or under) review by `reviewer`
    PAUSED = "PAUSED"  # was started, then a dependency became unfinished (automatic)
    DONE = "DONE"


class Priority(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are rejected


class _Patch(_Strict):
    """Partial update: omitted = unchanged; fields in NON_NULL can't be set to null."""
    NON_NULL: ClassVar[tuple[str, ...]] = ()
    expected_version: int | None = None

    @model_validator(mode="after")
    def _reject_null(self) -> "_Patch":
        for name in self.NON_NULL:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


# ---------- projects ----------

class ProjectCreate(_Strict):
    id: ProjectId  # short slug used everywhere (tasks, workers, launcher)
    name: ProjectName
    repo_path: RepoPath  # absolute path of the git repository workers check out
    default_branch: Branch | None = None  # base for worker branches; null = repo HEAD
    context: ProjectContext = ""  # what it is, layout, where things live
    setup: SetupCommands = []  # commands that prepare a fresh checkout (deps, venv)
    test_command: TestCommand = ""
    conventions: Conventions = []  # rules every change must follow


class ProjectPatch(_Patch):
    NON_NULL = ("name", "repo_path", "context", "setup", "test_command", "conventions")
    name: ProjectName | None = None
    repo_path: RepoPath | None = None
    default_branch: Branch | None = None  # null = repo HEAD
    context: ProjectContext | None = None
    setup: SetupCommands | None = None
    test_command: TestCommand | None = None
    conventions: Conventions | None = None


class Project(BaseModel):
    id: str
    name: str
    repo_path: str
    default_branch: str | None
    context: str
    setup: list[str]
    test_command: str
    conventions: list[str]
    version: int
    created_at: str
    updated_at: str


# ---------- tasks ----------

class TaskCreate(_Strict):
    goal: Goal
    # Omitted: inherited from `dependents` (blockers, escalations), else unscoped.
    project_id: ProjectId | None = None
    context: Context = ""
    # Every task is routed to a specific worker (agent name or role).
    assignee: Assignee
    priority: Priority = Priority.MEDIUM
    # Role that reviews the work: complete sends the task to REVIEW instead of DONE.
    reviewer: Assignee | None = None
    input_files: InputFiles = []
    constraints: Constraints = []
    depends: Depends = []
    # Existing tasks that should depend on this new one (e.g. to resolve their
    # blocker). The new id is appended to each one's `depends`.
    dependents: Depends = []
    acceptance_criteria: AcceptanceCriteria = []


class TaskPatch(_Patch):
    NON_NULL = (
        "goal", "context", "assignee", "priority",
        "input_files", "constraints", "depends", "acceptance_criteria", "artifacts",
    )
    goal: Goal | None = None
    priority: Priority | None = None
    context: Context | None = None
    assignee: Assignee | None = None
    reviewer: Assignee | None = None  # null = no review stage
    input_files: InputFiles | None = None
    constraints: Constraints | None = None
    depends: Depends | None = None
    acceptance_criteria: AcceptanceCriteria | None = None
    artifacts: Artifacts | None = None


class StatusChange(_Strict):
    to: Status
    assignee: Assignee | None = None  # optional reassignment; omitted/null keeps the current one
    expected_version: int | None = None
    lease_id: str | None = None  # if given, must match the current lease (fencing)
    lease_seconds: LeaseSeconds | None = None  # lease length when entering IN_PROGRESS
    artifacts: Artifacts | None = None  # e.g. sent together with to=DONE
    review_notes: ReviewNotes | None = None  # required when rejecting (REVIEW -> TODO)


class ClaimRequest(_Strict):
    assignee: Assignee
    project_id: ProjectId | None = None  # omitted: only unscoped tasks (never another project's)
    lease_seconds: LeaseSeconds | None = None


class HeartbeatRequest(_Strict):
    lease_id: str
    lease_seconds: LeaseSeconds | None = None


class Lease(BaseModel):
    task_id: str
    lease_id: str
    lease_expires_at: str


class Task(BaseModel):
    id: str
    project_id: str | None  # set at creation, never changes; null = unscoped
    status: Status
    priority: Priority
    # Highest priority among this task and every unfinished task that
    # (transitively) waits on it. Used for claim-next and board order.
    effective_priority: Priority
    effective_priority_from: str | None  # task whose priority was inherited; null if own
    assignee: str
    reviewer: str | None  # null = complete goes straight to DONE
    review_notes: str  # feedback from the last rejection; cleared on approval/resubmit
    review_rejected_count: int  # times a review sent this task back (never reset)
    goal: str
    context: str
    input_files: list[str]
    constraints: list[str]
    depends: list[str]
    dependents: list[str]  # tasks whose `depends` include this task
    acceptance_criteria: list[str]
    artifacts: list[str]
    lease_id: str | None  # set while IN_PROGRESS or a claimed REVIEW
    lease_expires_at: str | None
    lease_expired_count: int  # times this task was reclaimed after a missed heartbeat
    version: int
    created_at: str
    updated_at: str


# ---------- dispatcher ----------

class DispatcherWorker(_Strict):
    instance: Assignee
    project_id: ProjectId
    role: Assignee
    pid: int
    started: str | None = None


class DispatcherHeartbeat(_Strict):
    workers: Annotated[list[DispatcherWorker], Field(max_length=config.DISPATCHER_MAX_WORKERS_LISTED)] = []


class DispatcherUpdate(_Strict):
    enabled: bool


class Dispatcher(BaseModel):
    enabled: bool  # the switch: workers are started only while on
    alive: bool  # a dispatcher process reported within DISPATCHER_STALE_SECONDS
    last_seen: str | None
    updated_at: str | None  # when the switch last changed, and by whom
    updated_by: str | None
    workers: list[dict[str, Any]]  # running workers at the last report


class Board(BaseModel):
    WAITING: list[Task]
    TODO: list[Task]
    IN_PROGRESS: list[Task]
    REVIEW: list[Task]
    PAUSED: list[Task]
    DONE: list[Task]


class Event(BaseModel):
    id: int
    task_id: str
    type: str  # created | updated | status_changed | claimed | waiting | paused | ready | lease_expired | deleted
    actor: str | None
    version: int  # task version after this event (last version for `deleted`)
    changes: dict[str, list[Any]]  # field -> [old, new]
    meta: dict[str, Any] | None
    at: str
