"""Status kinds, transition rules and the status/transition definition models
(docs/design/statuses.md 5.1-5.3). Limits live in board/core/config.py."""

from enum import Enum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field

from board.core import config
from board.core.fields import text
from board.core.models import Patch, Strict


class Kind(str, Enum):
    """Fixed meaning of a status; the server's automatic moves are defined per kind."""
    WAITING = "waiting"  # not started, waiting on dependencies (automatic only)
    READY = "ready"  # can start; assignee's claim-next queue
    ACTIVE = "active"  # being worked on under a lease
    REVIEW = "review"  # waiting for or under review
    PAUSED = "paused"  # was started, then a dependency became unfinished (automatic only)
    DONE = "done"  # finished; satisfies dependents


# Kinds with exactly one status, which is always that kind's default.
SINGLETON_KINDS = (Kind.WAITING, Kind.PAUSED)
AUTOMATIC_KINDS = SINGLETON_KINDS  # only the server moves tasks into these


class Rule(str, Enum):
    """Named behaviour a transition can carry (5.4)."""
    REVIEW_GATE = "review_gate"
    APPROVE = "approve"
    REJECT = "reject"
    RESUBMIT = "resubmit"


# Rule -> (from kind, to kind) it applies to.
RULE_KINDS: dict[Rule, tuple[Kind, Kind]] = {
    Rule.REVIEW_GATE: (Kind.ACTIVE, Kind.DONE),
    Rule.APPROVE: (Kind.REVIEW, Kind.DONE),
    Rule.REJECT: (Kind.REVIEW, Kind.READY),
    Rule.RESUBMIT: (Kind.READY, Kind.REVIEW),
}


def _unique(items: list[Rule]) -> list[Rule]:
    if len(set(items)) != len(items):
        raise ValueError("contains duplicate entries")
    return items


StatusId = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,31}$")]
TransitionId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
StatusLabel = text(config.STATUS_LABEL_MAX_BYTES, required=True, one_line=True)
StatusDescription = text(config.STATUS_DESCRIPTION_MAX_BYTES)
Rules = Annotated[list[Rule], AfterValidator(_unique)]


class StatusCreate(Strict):
    id: StatusId  # the tasks.status value; immutable
    kind: Kind  # immutable
    label: StatusLabel | None = None  # None = id
    description: StatusDescription = ""
    position: int | None = None  # None = current max + 10
    default: bool = False  # always true for waiting/paused


class TransitionCreate(Strict):
    id: TransitionId  # name, e.g. "approve"; immutable
    from_status: StatusId
    to_status: StatusId
    rules: Rules = []
    description: StatusDescription = ""


class StatusPatch(Patch):
    NON_NULL = ("label", "description", "position", "default")
    label: StatusLabel | None = None
    description: StatusDescription | None = None
    position: int | None = None
    default: bool | None = None  # true makes this the kind's default; false on the default is refused


class TransitionPatch(Patch):
    NON_NULL = ("rules", "description")
    rules: Rules | None = None
    description: StatusDescription | None = None


class Status(BaseModel):
    id: str
    kind: Kind
    label: str
    description: str
    position: int
    default: bool
    version: int
    created_at: str
    updated_at: str


class Transition(BaseModel):
    id: str
    from_status: str
    to_status: str
    rules: list[Rule]
    description: str
    version: int
    created_at: str
    updated_at: str


class StatusReset(BaseModel):
    """POST /statuses/reset response: both tables after the reset."""
    statuses: list[Status]
    transitions: list[Transition]


class StatusDefaults(Strict):
    """The defaults file (board/statuses/defaults.json)."""
    statuses: list[StatusCreate]
    transitions: list[TransitionCreate] = []

