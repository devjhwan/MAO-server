import re
from enum import Enum
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Callable

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app import config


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


def utf8_len(s: str) -> int:
    return len(s.encode("utf-8"))


def _max_bytes(limit: int) -> Callable[[str], str]:
    def check(v: str) -> str:
        n = utf8_len(v)
        if n > limit:
            raise ValueError(f"exceeds {limit} bytes (got {n})")
        return v

    return check


def _single_line(v: str) -> str:
    if "\n" in v or "\r" in v:
        raise ValueError("must be a single line")
    return v


def _not_blank(v: str) -> str:
    if not v.strip():
        raise ValueError("must not be blank")
    return v


def _items_total_bytes(limit: int) -> Callable[[list[str]], list[str]]:
    def check(items: list[str]) -> list[str]:
        for i, item in enumerate(items):
            if not item.strip():
                raise ValueError(f"item {i} must not be blank")
        n = sum(utf8_len(x) for x in items)
        if n > limit:
            raise ValueError(f"total exceeds {limit} bytes (got {n})")
        return items

    return check


def _absolute_paths(items: list[str]) -> list[str]:
    for p in items:
        if not (PureWindowsPath(p).is_absolute() or PurePosixPath(p).is_absolute()):
            raise ValueError(f"not an absolute path: {p!r}")
    return items


def _unique(items: list[str]) -> list[str]:
    if len(set(items)) != len(items):
        raise ValueError("contains duplicate entries")
    return items


_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _artifact_refs(items: list[str]) -> list[str]:
    for p in items:
        if not (
            _URI_RE.match(p)
            or PureWindowsPath(p).is_absolute()
            or PurePosixPath(p).is_absolute()
        ):
            raise ValueError(f"not an absolute path or URI: {p!r}")
    return items


TaskId = Annotated[str, Field(pattern=r"^TK-\d{4,}$")]
ProjectId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
# Where results live: absolute paths or URIs (https://, file://, s3://, ...).
Artifacts = Annotated[
    list[Annotated[str, AfterValidator(_max_bytes(config.ARTIFACT_MAX_BYTES))]],
    Field(max_length=config.ARTIFACTS_MAX_ITEMS),
    AfterValidator(_artifact_refs),
    AfterValidator(_unique),
]
LeaseSeconds = Annotated[
    int, Field(ge=config.LEASE_MIN_SECONDS, le=config.LEASE_MAX_SECONDS)
]
Goal = Annotated[
    str,
    AfterValidator(_not_blank),
    AfterValidator(_single_line),
    AfterValidator(_max_bytes(config.GOAL_MAX_BYTES)),
]
Context = Annotated[str, AfterValidator(_max_bytes(config.CONTEXT_MAX_BYTES))]
ReviewNotes = Annotated[
    str,
    AfterValidator(_not_blank),
    AfterValidator(_max_bytes(config.REVIEW_NOTES_MAX_BYTES)),
]
Assignee = Annotated[
    str,
    AfterValidator(_not_blank),
    AfterValidator(_single_line),
    AfterValidator(_max_bytes(config.ASSIGNEE_MAX_BYTES)),
]
InputFiles = Annotated[
    list[str],
    Field(max_length=config.INPUT_FILES_MAX_ITEMS),
    AfterValidator(_absolute_paths),
    AfterValidator(_unique),
]
Constraints = Annotated[
    list[str],
    Field(max_length=config.LIST_MAX_ITEMS),
    AfterValidator(_items_total_bytes(config.CONSTRAINTS_MAX_BYTES)),
]
AcceptanceCriteria = Annotated[
    list[str],
    Field(max_length=config.LIST_MAX_ITEMS),
    AfterValidator(_items_total_bytes(config.ACCEPTANCE_CRITERIA_MAX_BYTES)),
]
Depends = Annotated[
    list[TaskId],
    Field(max_length=config.LIST_MAX_ITEMS),
    AfterValidator(_unique),
]


def _absolute_path(p: str) -> str:
    if not (PureWindowsPath(p).is_absolute() or PurePosixPath(p).is_absolute()):
        raise ValueError(f"not an absolute path: {p!r}")
    return p


def _single_line_items(items: list[str]) -> list[str]:
    for item in items:
        _single_line(item)
    return items


ProjectName = Annotated[
    str, AfterValidator(_not_blank), AfterValidator(_single_line),
    AfterValidator(_max_bytes(config.PROJECT_NAME_MAX_BYTES)),
]
RepoPath = Annotated[
    str, AfterValidator(_single_line), AfterValidator(_absolute_path),
    AfterValidator(_max_bytes(config.PROJECT_PATH_MAX_BYTES)),
]
Branch = Annotated[
    str, AfterValidator(_not_blank), AfterValidator(_single_line),
    AfterValidator(_max_bytes(config.PROJECT_BRANCH_MAX_BYTES)),
]
ProjectContext = Annotated[str, AfterValidator(_max_bytes(config.PROJECT_CONTEXT_MAX_BYTES))]
SetupCommands = Annotated[
    list[str], Field(max_length=config.LIST_MAX_ITEMS),
    AfterValidator(_single_line_items),
    AfterValidator(_items_total_bytes(config.PROJECT_SETUP_MAX_BYTES)),
]
TestCommand = Annotated[
    str, AfterValidator(_single_line), AfterValidator(_max_bytes(config.PROJECT_TEST_COMMAND_MAX_BYTES)),
]
Conventions = Annotated[
    list[str], Field(max_length=config.LIST_MAX_ITEMS),
    AfterValidator(_items_total_bytes(config.PROJECT_CONVENTIONS_MAX_BYTES)),
]


class _Strict(BaseModel):
    # Unknown fields are rejected.
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(_Strict):
    id: ProjectId  # short slug used everywhere (tasks, workers, launcher)
    name: ProjectName
    repo_path: RepoPath  # absolute path of the git repository workers check out
    default_branch: Branch | None = None  # base for worker branches; null = repo HEAD
    context: ProjectContext = ""  # what it is, layout, where things live
    setup: SetupCommands = []  # commands that prepare a fresh checkout (deps, venv)
    test_command: TestCommand = ""  # how to run the tests
    conventions: Conventions = []  # rules every change must follow


class ProjectPatch(_Strict):
    name: ProjectName | None = None
    repo_path: RepoPath | None = None
    default_branch: Branch | None = None  # null = repo HEAD
    context: ProjectContext | None = None
    setup: SetupCommands | None = None
    test_command: TestCommand | None = None
    conventions: Conventions | None = None
    expected_version: int | None = None

    @model_validator(mode="after")
    def _reject_null_for_required(self) -> "ProjectPatch":
        for name in ("name", "repo_path", "context", "setup", "test_command", "conventions"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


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


class TaskCreate(_Strict):
    goal: Goal
    # Project the task belongs to. Omitted: inherited from `dependents` (blockers,
    # escalations); otherwise the task is unscoped (only project-less claims get it).
    project_id: ProjectId | None = None
    context: Context = ""
    # Required: agents are heterogeneous, so every task is routed to a specific
    # worker (agent name or role); claim-next only hands out a worker's own tasks.
    assignee: Assignee
    priority: Priority = Priority.MEDIUM
    # Role that reviews the work: complete sends the task to REVIEW instead of DONE.
    reviewer: Assignee | None = None
    input_files: InputFiles = []
    constraints: Constraints = []
    depends: Depends = []
    # Existing tasks that should depend on this new one (e.g. a task created to
    # resolve their blocker). The new id is appended to each one's `depends`.
    dependents: Depends = []
    acceptance_criteria: AcceptanceCriteria = []


_NON_NULLABLE = (
    "goal", "context", "assignee", "priority",
    "input_files", "constraints", "depends", "acceptance_criteria", "artifacts",
)


class TaskPatch(_Strict):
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
    expected_version: int | None = None

    @model_validator(mode="after")
    def _reject_null_for_required(self) -> "TaskPatch":
        for name in _NON_NULLABLE:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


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
    # Only tasks of this project. Omitted: only unscoped tasks (never another project's).
    project_id: ProjectId | None = None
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
    # Read-only: highest priority among this task and every unfinished task
    # that (transitively) waits on it. Used for claim-next and board order.
    effective_priority: Priority
    effective_priority_from: str | None  # task whose priority was inherited; null if own
    assignee: str | None  # always set for tasks created by this version; null only in legacy rows
    reviewer: str | None  # role that reviews the work; null = complete goes straight to DONE
    review_notes: str  # feedback from the last rejection (REVIEW -> TODO); cleared on approval
    review_rejected_count: int  # times a review sent this task back (never reset)
    goal: str
    context: str
    input_files: list[str]
    constraints: list[str]
    depends: list[str]
    dependents: list[str]  # read-only: tasks whose `depends` include this task
    acceptance_criteria: list[str]
    artifacts: list[str]
    lease_id: str | None  # set while IN_PROGRESS
    lease_expires_at: str | None
    lease_expired_count: int  # times this task was reclaimed after a missed heartbeat
    version: int
    created_at: str
    updated_at: str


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
