"""Status change, claim and lease models. Field types and limits live in board/core/fields.py."""

from pydantic import BaseModel

from board.core.fields import Artifacts, Assignee, LeaseSeconds, ProjectId, ReviewNotes
from board.core.models import Strict


class StatusChange(Strict):
    to: str  # id of a row in `statuses`; unknown ids give 422 VALIDATION_ERROR
    assignee: Assignee | None = None  # optional reassignment; omitted/null keeps the current one
    expected_version: int | None = None
    lease_id: str | None = None  # if given, must match the current lease (fencing)
    lease_seconds: LeaseSeconds | None = None  # lease length when entering an `active` status
    artifacts: Artifacts | None = None  # e.g. sent together with to=DONE
    review_notes: ReviewNotes | None = None  # required on transitions with the `reject` rule


class ClaimRequest(Strict):
    assignee: Assignee
    project_id: ProjectId | None = None  # omitted: the inbox project (never another project's tasks)
    lease_seconds: LeaseSeconds | None = None


class HeartbeatRequest(Strict):
    lease_id: str
    lease_seconds: LeaseSeconds | None = None


class Lease(BaseModel):
    task_id: str
    lease_id: str
    lease_expires_at: str
