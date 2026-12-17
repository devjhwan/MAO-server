from typing import Annotated

from pydantic import BaseModel, Field

from board.core.models import Line, Strict

Repo = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")]
RoutineId = Annotated[str, Field(pattern=r"^trig_[A-Za-z0-9]+$")]
Branch = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")]
# Never empty: with no required check everything would merge to staging.
Checks = Annotated[list[Line], Field(min_length=1, max_length=20)]
# Plain text kept as given, line breaks included; "" for none.
Description = Annotated[str, Field(max_length=500)]


class ProjectCreate(Strict):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
    name: Line
    repo: Repo
    routine_id: RoutineId
    staging_branch: Branch = "staging"
    main_branch: Branch = "main"
    checks: Checks = ["test"]
    qa: bool = True
    description: Description = ""


class ProjectPatch(Strict):
    """Omitted = unchanged; null is refused."""
    name: Line = None  # type: ignore[assignment]
    routine_id: RoutineId = None  # type: ignore[assignment]
    checks: Checks = None  # type: ignore[assignment]
    qa: bool = None  # type: ignore[assignment]
    description: Description = None  # type: ignore[assignment]


class Project(BaseModel):
    id: str
    name: str
    repo: str
    routine_id: str
    staging_branch: str
    main_branch: str
    checks: list[str]
    qa: bool
    description: str
    created_at: str
