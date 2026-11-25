"""Tool error results shared by the worker and orchestrator tools."""

from typing import Any

from mao_mcp.client import MaoError


class ToolFailure(Exception):
    """A tool error result for the agent (no traceback)."""

    def __init__(self, text: str, code: str | None = None) -> None:
        super().__init__(text)
        self.text = text
        self.code = code


def fail(e: MaoError) -> ToolFailure:
    return ToolFailure(e.to_text(), e.code)


def drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}
