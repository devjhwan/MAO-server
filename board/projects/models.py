"""Project request/response models. Field types and limits live in board/core/fields.py."""

from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from board.core import config
from board.core.fields import (
    Branch, Conventions, ProjectContext, ProjectId, ProjectKey, ProjectName, ProjectText, RepoName, RepoPath,
    SetupCommands, TestCommand,
)
from board.core.models import Patch, Strict


class Repo(Strict):
    name: RepoName  # unique in the project; workflows refer to repos by it
    path: RepoPath  # absolute path of the git repository
    default_branch: Branch | None = None  # base for workflow branches; null = repo HEAD
    setup: SetupCommands = []  # commands that prepare a fresh checkout (deps, venv)
    test_command: TestCommand = ""


Repos = Annotated[list[Repo], Field(max_length=config.PROJECT_REPOS_MAX)]


def _unique_names(repos: list[Repo] | None) -> list[Repo] | None:
    if repos is not None and len({r.name for r in repos}) != len(repos):
        raise ValueError("repo names must be unique")
    return repos


class ProjectCreate(Strict):
    id: ProjectId  # short slug used everywhere
    key: ProjectKey  # immutable unique code, e.g. MS (uppercased on input)
    name: ProjectName
    context: ProjectContext = ""  # what it is, layout, where things live
    conventions: Conventions = []  # rules every change must follow
    repos: Repos = []
    goal: ProjectText = ""  # human-confirmed (docs/design/workflow-model.md 8)
    strategy: ProjectText = ""
    feedback: ProjectText = ""

    _repos = field_validator("repos")(_unique_names)


class ProjectPatch(Patch):
    NON_NULL = ("name", "context", "conventions", "repos", "goal", "strategy", "feedback")
    name: ProjectName | None = None
    context: ProjectContext | None = None
    conventions: Conventions | None = None
    repos: Repos | None = None  # replaces the whole list
    goal: ProjectText | None = None
    strategy: ProjectText | None = None
    feedback: ProjectText | None = None

    _repos = field_validator("repos")(_unique_names)


class RepoOut(BaseModel):
    name: str
    path: str
    default_branch: str | None
    setup: list[str]
    test_command: str


class Project(BaseModel):
    id: str
    key: str
    name: str
    context: str
    conventions: list[str]
    repos: list[RepoOut]
    goal: str
    strategy: str
    feedback: str
    workflows: dict[str, int]  # workflow state -> count
    version: int
    created_at: str
    updated_at: str
