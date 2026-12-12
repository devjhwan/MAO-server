from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from board.core.models import Line, Strict, Text
from board.core.pages import PageQuery

State = Literal["open", "closed"]


def _unique(ids: list[str]) -> list[str]:
    if len(set(ids)) != len(ids):
        raise ValueError("project ids must not repeat")
    return ids


ProjectIds = Annotated[list[str], Field(min_length=1, description="Ids of the projects the work concerns, from list_projects"),
                       AfterValidator(_unique)]
ParentId = Annotated[int | None, Field(description=(
    "The issue this one is a part of; null: a top-level issue. At most 8 levels deep, no cycles, and an open issue "
    "cannot be under a closed one"))]


class IssueCreate(Strict):
    project_ids: ProjectIds
    title: Annotated[Line, Field(description="Short name of the work")]
    body: Annotated[Text, Field(description="The problem, improvement or idea, complete enough to act on later")]
    parent_id: ParentId = None


class IssuePatch(Strict):
    """Omitted = unchanged; null is refused except for parent_id, where it detaches the issue from its parent."""
    project_ids: ProjectIds = None  # type: ignore[assignment]
    title: Line = None  # type: ignore[assignment]
    body: Text = None  # type: ignore[assignment]
    parent_id: ParentId = None


class IssueClose(Strict):
    reason: Annotated[Literal["done", "dropped"], Field(
        description="done: the work was done; dropped: it is no longer needed")]


class IssueQuery(PageQuery):
    project_id: Annotated[str | None, Field(description="Only issues that concern this project")] = None
    state: State | None = None
    q: Annotated[str | None, Field(description="Text to look for in title or body")] = None
    parent_id: Annotated[int | None, Field(description="Only the direct children of this issue")] = None
    top_level: Annotated[bool, Field(description="Only issues without a parent")] = False


class JobIssue(Strict):
    issue_id: Annotated[int | None, Field(description="The issue to link the job to; null unlinks it")]
