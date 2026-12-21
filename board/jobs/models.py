from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator

from board.core.models import Line, Strict, Text
from board.core.pages import PageQuery, integer

# Plain text for people, kept as given, line breaks included; "" for none. Never sent to sessions.
Summary = Annotated[str, Field(max_length=1000, description=(
    "A short summary in Korean for people: what the job changes and why; not sent to sessions"))]

NEEDS_PERSON = "needs a person to merge"  # the detail of a checking job the server leaves to a person
QA_FAILED = "the QA tests failed: waiting for a fix"
QA_DISPUTED = "the implement session says a QA test is wrong"  # after NEEDS_PERSON

State = Literal["queued", "running", "checking", "staged", "released", "failed", "cancelled"]


class JobCreate(Strict):
    project_id: Annotated[str, Field(description="Project id, from list_projects")]
    title: Annotated[Line, Field(description="Short name of the job")]
    request: Annotated[Text, Field(description=(
        "What the user wants, complete: the session that does the job sees only this and cannot ask. "
        "Include the user's own words and every answer they gave."))]
    criteria: Annotated[list[Line], Field(
        min_length=1, max_length=20, description="Checkable conditions the result must meet")]
    depends: Annotated[list[int], Field(
        max_length=20, description="Ids of jobs that must be on staging before this one starts")] = []
    light: Annotated[bool, Field(description=(
        "True only for a small edit that cannot break behaviour (wording, comments, docs, styling). Otherwise a QA session "
        "checks the result before it reaches staging."))] = False
    issue_id: Annotated[int | None, Field(description=(
        "The issue this job works on, from list_issues; it must concern the job's project"))] = None
    summary: Summary = ""


class JobRevise(Strict):
    change: Annotated[Text, Field(description=(
        "What should be different from the job on staging, and why, complete: the session sees the original request, "
        "its conditions and its pull request, plus only this. Include the user's own words and every answer they gave."))]
    criteria: Annotated[list[Line], Field(min_length=1, max_length=20, description=(
        "Every checkable condition the result must meet after the change, including the original ones that still hold"))]
    title: Annotated[Line | None, Field(description="Short name of the new job. Default: Revise job <id>: <its title>")] = None
    light: Annotated[bool, Field(description=JobCreate.model_fields["light"].description)] = False


class JobAmend(Strict):
    """Omitted = unchanged; null is refused."""
    request: Annotated[Text, Field(description=JobCreate.model_fields["request"].description)] = None  # type: ignore[assignment]
    criteria: Annotated[list[Line], Field(
        min_length=1, max_length=20, description=JobCreate.model_fields["criteria"].description)] = None  # type: ignore[assignment]
    summary: Summary = None  # type: ignore[assignment]

    @model_validator(mode="after")
    def _not_empty(self) -> "JobAmend":
        if not self.model_fields_set:
            raise ValueError("give request, criteria, summary or several of them")
        return self


class QaJudgement(Strict):
    wrong: Annotated[bool, Field(description=(
        "True: the failing QA tests are wrong, and a new QA session fixes them. False: they are right, and the "
        "implement session must fix the code"))]
    reason: Annotated[Text, Field(description="Why, in the user's words; the session is told it")]


class JobQuery(PageQuery):
    project_id: str | None = None
    state: State | None = None
    q: Annotated[str | None, Field(description="Text to look for in past work")] = None
    issue_id: Annotated[Annotated[int, BeforeValidator(integer)] | None,
                        Field(description="Only the jobs linked to this issue")] = None
