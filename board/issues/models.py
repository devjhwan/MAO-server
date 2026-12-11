import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field

from board.core.models import Line, Strict, Text

State = Literal["open", "closed"]


def _unique(ids: list[str]) -> list[str]:
    if len(set(ids)) != len(ids):
        raise ValueError("project ids must not repeat")
    return ids


def _integer(value: object) -> object:
    # Query strings arrive as text; "1.0", "abc" and true are not counts.
    if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"-?\d+", value))):
        raise ValueError("must be an integer")
    return value


ProjectIds = Annotated[list[str], Field(min_length=1, description="Ids of the projects the work concerns, from list_projects"),
                       AfterValidator(_unique)]


class IssueCreate(Strict):
    project_ids: ProjectIds
    title: Annotated[Line, Field(description="Short name of the work")]
    body: Annotated[Text, Field(description="The problem, improvement or idea, complete enough to act on later")]


class IssuePatch(Strict):
    """Omitted = unchanged; null is refused."""
    project_ids: ProjectIds = None  # type: ignore[assignment]
    title: Line = None  # type: ignore[assignment]
    body: Text = None  # type: ignore[assignment]


class IssueClose(Strict):
    reason: Annotated[Literal["done", "dropped"], Field(
        description="done: the work was done; dropped: it is no longer needed")]


class IssueQuery(Strict):
    project_id: Annotated[str | None, Field(description="Only issues that concern this project")] = None
    state: State | None = None
    q: Annotated[str | None, Field(description="Text to look for in title or body")] = None
    page: Annotated[int, BeforeValidator(_integer), Field(ge=1)] = 1
    size: Annotated[int, BeforeValidator(_integer), Field(ge=1, le=100)] = 20


class JobIssue(Strict):
    issue_id: Annotated[int | None, Field(description="The issue to link the job to; null unlinks it")]
