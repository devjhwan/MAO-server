"""Task request/response models (docs/design/workflow-model.md 7). Field types and
limits live in board/core/fields.py."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from board.core.fields import Artifacts, Constraints, CriterionNums, Inputs, Reason, TaskNote, Title
from board.core.models import Patch, Strict

TaskState = Literal["waiting", "in_progress", "done", "blocked", "cancelled"]
# `after`: a task id of the same workflow, "first", or omitted (= last).
After = str | None


class TaskCreate(Strict):
    title: Title  # outcome-shaped; doubles as the goal
    constraints: Constraints = []
    inputs: Inputs = []  # files, documents, earlier tasks' results
    criteria: CriterionNums = []  # exit criteria this task contributes to
    after: After = None
    reason: Reason | None = None  # required once the plan has started


class TaskPatch(Patch):
    NON_NULL = ("title", "constraints", "inputs", "criteria", "artifacts")
    title: Title | None = None
    constraints: Constraints | None = None
    inputs: Inputs | None = None
    criteria: CriterionNums | None = None
    artifacts: Artifacts | None = None
    after: After = None  # move; "first" or a task id
    reason: Reason | None = None


class TaskStateChange(Strict):
    to: TaskState
    note: TaskNote | None = None  # done: short when fine, detailed on trouble
    concern: bool = False  # done: the note reports a failure or worry
    reason: Reason | None = None  # blocked, cancelled
    request_id: int | None = Field(default=None, ge=1)  # blocked: the request it waits for
    artifacts: Artifacts | None = None


class Task(BaseModel):
    id: str  # <KEY>-<n>
    former_ids: list[str]
    project_id: str
    workflow_id: str
    position: float
    title: str
    constraints: list[str]
    inputs: list[str]
    criteria: list[int]
    state: TaskState
    planned: bool  # false: added after the plan started
    edited: bool  # changed after the plan started
    blocked_reason: str | None
    request_id: int | None
    note: str
    concern: bool
    artifacts: list[str]
    change_reason: str | None  # last add/edit/cancel reason
    legacy: dict[str, Any] | None  # task-board fields of migrated tasks
    version: int
    created_at: str
    updated_at: str
    started_at: str | None
    done_at: str | None
