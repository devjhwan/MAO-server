"""Event models (docs/design/workflow-model.md 9)."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from board.core import config
from board.core.fields import SessionId, WorkflowId, text

Subject = Literal["project", "workflow", "criterion", "task", "request", "session", "tool"]


class Event(BaseModel):
    id: int
    project_id: str | None
    workflow_id: str | None
    subject: str
    subject_id: str | None
    type: str
    actor: str | None
    token: str | None  # authenticated token name; null for system events or MAO_AUTH=off
    version: int | None
    changes: dict[str, list[Any]]
    meta: dict[str, Any] | None
    at: str


class ToolEvent(BaseModel):
    """One tool call, sent by a Claude Code hook. Output bodies are never sent."""
    workflow_id: WorkflowId
    session_id: SessionId
    agent_id: str | None = Field(default=None, max_length=128)  # set for subagent calls
    tool: text(config.TOOL_NAME_MAX_BYTES, required=True, one_line=True)  # type: ignore[valid-type]
    target: str | None = Field(default=None, max_length=4000)  # cut to TOOL_TARGET_MAX_BYTES on save
    ok: bool
    duration_ms: int | None = Field(default=None, ge=0)
    transcript_path: str | None = Field(default=None, max_length=1024)
