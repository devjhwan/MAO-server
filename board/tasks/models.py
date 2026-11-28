"""Task priorities and request/response models. Field types and limits live in
board/core/fields.py. Statuses are rows of the `statuses` table (board/statuses/);
the `Status` enum and constants below are the defaults, still used by workflow/."""

from enum import Enum
from typing import Any

from pydantic import BaseModel

from board.core.fields import (
    AcceptanceCriteria, Artifacts, Assignee, Constraints, Context, Depends, Goal, InputFiles, ProjectId,
)
from board.core.models import Patch, Strict
from board.statuses.models import Kind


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


WAITING, TODO, IN_PROGRESS, REVIEW, PAUSED, DONE = (
    Status.WAITING, Status.TODO, Status.IN_PROGRESS, Status.REVIEW, Status.PAUSED, Status.DONE,
)
AUTOMATIC = (WAITING, PAUSED)
STARTED = (IN_PROGRESS, PAUSED)

JSON_FIELDS = ("input_files", "constraints", "acceptance_criteria", "artifacts")
TASK_FIELDS = (
    "project_id", "status", "priority", "assignee", "reviewer", "goal", "context", "input_files",
    "constraints", "depends", "acceptance_criteria", "artifacts",
)
PRIORITIES = list(Priority)
PRIORITY_RANK = {p.value: i for i, p in enumerate(PRIORITIES)}  # CRITICAL=0 ... LOW=3


class TaskCreate(Strict):
    goal: Goal
    # Omitted: inherited from `dependents` (blockers, escalations); with neither,
    # creation fails with PROJECT_REQUIRED. Use "inbox" only if no project fits.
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


class TaskPatch(Patch):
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


class Task(BaseModel):
    id: str  # <KEY>-<n>, numbered per project key, never reused
    former_ids: list[str]  # old IDs that still resolve to this task (task_aliases); usually []
    project_id: str  # set at creation, never changes ("inbox" if no project fits)
    status: str  # id of a row in `statuses` (GET /statuses)
    status_kind: Kind  # kind of `status` (read-only)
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


# GET /board: status id -> tasks, one key per status in board order (position, id).
Board = dict[str, list[Task]]


class Event(BaseModel):
    id: int
    task_id: str
    type: str  # created | updated | status_changed | claimed | waiting | paused | ready | lease_expired | deleted | id_changed
    actor: str | None
    version: int  # task version after this event (last version for `deleted`)
    changes: dict[str, list[Any]]  # field -> [old, new]
    meta: dict[str, Any] | None
    at: str
