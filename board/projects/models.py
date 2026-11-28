"""Project request/response models. Field types and limits live in board/core/fields.py."""

from pydantic import BaseModel

from board.core.fields import Branch, Conventions, ProjectContext, ProjectId, ProjectKey, ProjectName, RepoPath, SetupCommands, TestCommand
from board.core.models import Patch, Strict


class ProjectCreate(Strict):
    id: ProjectId  # short slug used everywhere (tasks, workers, launcher)
    key: ProjectKey  # immutable unique code, e.g. MS (uppercased on input)
    name: ProjectName
    repo_path: RepoPath  # absolute path of the git repository workers check out
    default_branch: Branch | None = None  # base for worker branches; null = repo HEAD
    context: ProjectContext = ""  # what it is, layout, where things live
    setup: SetupCommands = []  # commands that prepare a fresh checkout (deps, venv)
    test_command: TestCommand = ""
    conventions: Conventions = []  # rules every change must follow


class ProjectPatch(Patch):
    NON_NULL = ("name", "repo_path", "context", "setup", "test_command", "conventions")
    name: ProjectName | None = None
    repo_path: RepoPath | None = None
    default_branch: Branch | None = None  # null = repo HEAD
    context: ProjectContext | None = None
    setup: SetupCommands | None = None
    test_command: TestCommand | None = None
    conventions: Conventions | None = None


class Project(BaseModel):
    id: str
    key: str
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
