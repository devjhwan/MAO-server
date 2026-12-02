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


# IDs. Input is matched case-insensitively and resolved by the services.
TaskId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{1,5}-\d+$")]
WorkflowId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{1,5}-[Ww]\d+$")]
ProjectId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
RepoName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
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

# Workflows, criteria, tasks, requests
Title = text(config.TITLE_MAX_BYTES, required=True, one_line=True)
WorkflowGoal = text(config.WORKFLOW_GOAL_MAX_BYTES)
Intent = text(config.INTENT_MAX_BYTES, required=True)
Interpretation = text(config.INTERPRETATION_MAX_BYTES)
CriterionText = text(config.CRITERION_MAX_BYTES, required=True, one_line=True)
Criteria = Annotated[list[CriterionText], Field(max_length=config.CRITERIA_MAX)]
CriterionNums = Annotated[list[Annotated[int, Field(ge=1)]], Field(max_length=config.CRITERIA_MAX), AfterValidator(_unique)]
Evidence = text(config.EVIDENCE_MAX_BYTES, required=True)
ReviewNotes = text(config.REVIEW_NOTES_MAX_BYTES, required=True)
Reason = text(config.REASON_MAX_BYTES, required=True, one_line=True)
Constraints = text_list(config.CONSTRAINTS_MAX_BYTES)
Inputs = text_list(config.INPUTS_MAX_BYTES, one_line=True)
TaskNote = text(config.TASK_NOTE_MAX_BYTES, required=True)
LeadRisks = text_list(config.LEAD_RISKS_MAX_BYTES, one_line=True)
RequestText = text(config.REQUEST_TEXT_MAX_BYTES, required=True)
SessionId = text(config.SESSION_ID_MAX_BYTES, required=True, one_line=True)
# A subagent's id as Claude Code reports it (hooks send `<agent_type>/<agent_id>`).
AgentId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-fA-F]{7,64}$")]
WorkflowDepends = Annotated[list[WorkflowId], Field(max_length=config.WORKFLOW_DEPENDS_MAX)]
# Where results live: absolute paths, URIs (https://, file://, ...) or commit SHAs.
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _artifact(p: str) -> str:
    if not (_URI_RE.match(p) or _is_abs(p) or _SHA_RE.match(p)):
        raise ValueError(f"not an absolute path, URI or commit SHA: {p!r}")
    return p


Artifacts = Annotated[
    list[Annotated[str, AfterValidator(_max_bytes(config.ARTIFACT_MAX_BYTES))]],
    Field(max_length=config.ARTIFACTS_MAX_ITEMS), AfterValidator(_each(_artifact)), AfterValidator(_unique),
]

# Projects
ProjectName = text(config.PROJECT_NAME_MAX_BYTES, required=True, one_line=True)
RepoPath = text(config.PROJECT_PATH_MAX_BYTES, required=True, one_line=True, path=True)
Branch = text(config.PROJECT_BRANCH_MAX_BYTES, required=True, one_line=True)
ProjectContext = text(config.PROJECT_CONTEXT_MAX_BYTES)
ProjectText = text(config.PROJECT_TEXT_MAX_BYTES)
SetupCommands = text_list(config.PROJECT_SETUP_MAX_BYTES, one_line=True)
TestCommand = text(config.PROJECT_TEST_COMMAND_MAX_BYTES, one_line=True)
Conventions = text_list(config.PROJECT_CONVENTIONS_MAX_BYTES)
