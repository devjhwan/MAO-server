"""Validated field types for the API models (limits from board/core/config.py, bytes = UTF-8)."""

import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Callable

from pydantic import AfterValidator, BeforeValidator, Field

from board.core import config


def utf8_len(s: str) -> int:
    return len(s.encode("utf-8"))


def _max_bytes(limit: int) -> Callable[[str], str]:
    def check(v: str) -> str:
        if (n := utf8_len(v)) > limit:
            raise ValueError(f"exceeds {limit} bytes (got {n})")
        return v
    return check


def _single_line(v: str) -> str:
    if "\n" in v or "\r" in v:
        raise ValueError("must be a single line")
    return v


def _not_blank(v: str) -> str:
    if not v.strip():
        raise ValueError("must not be blank")
    return v


def _is_abs(p: str) -> bool:
    return PureWindowsPath(p).is_absolute() or PurePosixPath(p).is_absolute()


def _absolute_path(p: str) -> str:
    if not _is_abs(p):
        raise ValueError(f"not an absolute path: {p!r}")
    return p


_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _artifact_ref(p: str) -> str:
    if not (_URI_RE.match(p) or _is_abs(p)):
        raise ValueError(f"not an absolute path or URI: {p!r}")
    return p


def _each(check: Callable[[str], str]) -> Callable[[list[str]], list[str]]:
    def run(items: list[str]) -> list[str]:
        for item in items:
            check(item)
        return items
    return run


def _unique(items: list[str]) -> list[str]:
    if len(set(items)) != len(items):
        raise ValueError("contains duplicate entries")
    return items


def _items_total_bytes(limit: int) -> Callable[[list[str]], list[str]]:
    def check(items: list[str]) -> list[str]:
        for i, item in enumerate(items):
            if not item.strip():
                raise ValueError(f"item {i} must not be blank")
        if (n := sum(utf8_len(x) for x in items)) > limit:
            raise ValueError(f"total exceeds {limit} bytes (got {n})")
        return items
    return check


def text(limit: int, *, required: bool = False, one_line: bool = False, path: bool = False) -> Any:
    """str with a byte limit; optionally non-blank, single-line, absolute path."""
    checks = [c for on, c in ((required, _not_blank), (one_line, _single_line), (path, _absolute_path)) if on]
    return Annotated[(str, *map(AfterValidator, [*checks, _max_bytes(limit)]))]


def text_list(total: int, *, one_line: bool = False) -> Any:
    """Up to LIST_MAX_ITEMS non-blank strings with a total byte limit."""
    checks = [_each(_single_line)] if one_line else []
    return Annotated[(list[str], Field(max_length=config.LIST_MAX_ITEMS), *map(AfterValidator, [*checks, _items_total_bytes(total)]))]


# Task ID input: `<KEY>-<n>` (e.g. MS-12; legacy TK-0001 and lowercase also pass the format).
TaskId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{1,5}-\d+$")]
ProjectId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
# Project key: 2-6 chars, uppercase letter first. Input is uppercased before checks.
PROJECT_KEY_PATTERN = r"^[A-Z][A-Z0-9]{1,5}$"
RESERVED_PROJECT_KEYS = frozenset({"TK"})  # legacy task ID prefix


def _upper(v: Any) -> Any:
    return v.upper() if isinstance(v, str) else v


def _not_reserved_key(v: str) -> str:
    if v in RESERVED_PROJECT_KEYS:
        raise ValueError(f"key {v} is reserved")
    return v


ProjectKey = Annotated[str, BeforeValidator(_upper), Field(pattern=PROJECT_KEY_PATTERN), AfterValidator(_not_reserved_key)]
LeaseSeconds = Annotated[int, Field(ge=config.LEASE_MIN_SECONDS, le=config.LEASE_MAX_SECONDS)]

# Tasks
Goal = text(config.GOAL_MAX_BYTES, required=True, one_line=True)
Context = text(config.CONTEXT_MAX_BYTES)
Assignee = text(config.ASSIGNEE_MAX_BYTES, required=True, one_line=True)
ReviewNotes = text(config.REVIEW_NOTES_MAX_BYTES, required=True)
Constraints = text_list(config.CONSTRAINTS_MAX_BYTES)
AcceptanceCriteria = text_list(config.ACCEPTANCE_CRITERIA_MAX_BYTES)
InputFiles = Annotated[
    list[str], Field(max_length=config.INPUT_FILES_MAX_ITEMS), AfterValidator(_each(_absolute_path)), AfterValidator(_unique),
]
Depends = Annotated[list[TaskId], Field(max_length=config.LIST_MAX_ITEMS), AfterValidator(_unique)]
# Where results live: absolute paths or URIs (https://, file://, s3://, ...).
Artifacts = Annotated[
    list[Annotated[str, AfterValidator(_max_bytes(config.ARTIFACT_MAX_BYTES))]],
    Field(max_length=config.ARTIFACTS_MAX_ITEMS), AfterValidator(_each(_artifact_ref)), AfterValidator(_unique),
]

# Projects
ProjectName = text(config.PROJECT_NAME_MAX_BYTES, required=True, one_line=True)
RepoPath = text(config.PROJECT_PATH_MAX_BYTES, one_line=True, path=True)
Branch = text(config.PROJECT_BRANCH_MAX_BYTES, required=True, one_line=True)
ProjectContext = text(config.PROJECT_CONTEXT_MAX_BYTES)
SetupCommands = text_list(config.PROJECT_SETUP_MAX_BYTES, one_line=True)
TestCommand = text(config.PROJECT_TEST_COMMAND_MAX_BYTES, one_line=True)
Conventions = text_list(config.PROJECT_CONVENTIONS_MAX_BYTES)
