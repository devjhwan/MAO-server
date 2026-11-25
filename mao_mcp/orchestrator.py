"""Orchestrator tool logic: board and project management. No leases."""

from typing import Any

from mao_mcp import fmt
from mao_mcp.client import MaoClient, MaoError
from mao_mcp.common import ToolFailure, drop_none, fail
from mao_mcp.config import Settings

TASK_UPDATABLE = (
    "goal", "priority", "context", "assignee", "reviewer", "input_files", "constraints",
    "depends", "acceptance_criteria", "artifacts",
)
PROJECT_UPDATABLE = ("name", "repo_path", "default_branch", "context", "setup", "test_command", "conventions")


class OrchestratorCore:
    def __init__(self, settings: Settings, client: MaoClient | None = None) -> None:
        self.settings = settings
        self._client = client or MaoClient(settings)

    def _call(self, fn, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except MaoError as e:
            raise fail(e) from None

    def _patch(self, send, item_id: str, allowed: tuple[str, ...], expected_version: int | None, fields: dict[str, Any]) -> Any:
        """PATCH only the given fields; None means "unchanged"."""
        unknown = set(fields) - set(allowed)
        if unknown:
            raise ToolFailure(f"ERROR VALIDATION_ERROR: not updatable: {', '.join(sorted(unknown))}", "VALIDATION_ERROR")
        body = drop_none(fields)
        if not body:
            raise ToolFailure("ERROR VALIDATION_ERROR: no fields to update", "VALIDATION_ERROR")
        return self._call(send, item_id, drop_none({**body, "expected_version": expected_version}))

    # ---------- tasks ----------

    def create_task(
        self, goal: str, assignee: str, project_id: str | None = None, context: str = "",
        priority: str | None = None, input_files: list[str] | None = None, constraints: list[str] | None = None,
        acceptance_criteria: list[str] | None = None, depends: list[str] | None = None, reviewer: str | None = None,
    ) -> str:
        body = drop_none({
            "goal": goal, "assignee": assignee, "project_id": project_id, "context": context,
            "priority": priority, "reviewer": reviewer, "input_files": list(input_files or []),
            "constraints": list(constraints or []), "acceptance_criteria": list(acceptance_criteria or []),
            "depends": list(depends or []),
        })
        return f"Created {fmt.task_line(self._call(self._client.create_task, body), with_status=True)}"

    def list_tasks(
        self, status: str | None = None, assignee: str | None = None, priority: str | None = None,
        reviewer: str | None = None, project_id: str | None = None,
    ) -> str:
        params = drop_none({"status": status, "assignee": assignee, "priority": priority, "reviewer": reviewer, "project_id": project_id})
        return fmt.task_list(self._call(self._client.list_tasks, **params))

    def get_task(self, task_id: str) -> str:
        return fmt.full_task(self._call(self._client.get_task, task_id))

    def get_board(self, project_id: str | None = None) -> str:
        return fmt.board(self._call(self._client.board, project_id))

    def task_history(self, task_id: str) -> str:
        return "\n".join(fmt.event_line(e) for e in self._call(self._client.history, task_id)) or "(no history)"

    def update_task(self, task_id: str, expected_version: int | None = None, **fields: Any) -> str:
        t = self._patch(self._client.update_task, task_id, TASK_UPDATABLE, expected_version, fields)
        return f"Updated {fmt.task_line(t, with_status=True)} (version {t['version']})"

    def change_status(
        self, task_id: str, to: str, assignee: str | None = None,
        expected_version: int | None = None, review_notes: str | None = None,
    ) -> str:
        body = drop_none({"to": to, "assignee": assignee, "expected_version": expected_version, "review_notes": review_notes})
        t = self._call(self._client.change_status, task_id, body)
        return f"{fmt.task_line(t, with_status=True)} (version {t['version']})"

    def events(self, after: int | None = None, limit: int = 50) -> str:
        evs = self._call(self._client.events, after=after or 0, limit=limit)
        if not evs:
            return f"(no events after {after or 0})"
        return "\n".join([*(fmt.event_line(e) for e in evs), f"next: events(after={evs[-1]['id']})"])

    # ---------- dispatcher ----------

    def get_dispatcher(self) -> str:
        return fmt.dispatcher(self._call(self._client.get_dispatcher))

    def set_dispatcher(self, enabled: bool) -> str:
        return fmt.dispatcher(self._call(self._client.set_dispatcher, enabled))

    # ---------- projects ----------

    def list_projects(self) -> str:
        return fmt.project_list(self._call(self._client.list_projects))

    def get_project(self, project_id: str) -> str:
        return fmt.full_project(self._call(self._client.get_project, project_id))

    def create_project(
        self, id: str, name: str, repo_path: str, default_branch: str | None = None, context: str = "",
        setup: list[str] | None = None, test_command: str = "", conventions: list[str] | None = None,
    ) -> str:
        body = drop_none({
            "id": id, "name": name, "repo_path": repo_path, "default_branch": default_branch, "context": context,
            "setup": list(setup or []), "test_command": test_command, "conventions": list(conventions or []),
        })
        return f"Created project {fmt.project_line(self._call(self._client.create_project, body))}"

    def update_project(self, project_id: str, expected_version: int | None = None, **fields: Any) -> str:
        p = self._patch(self._client.update_project, project_id, PROJECT_UPDATABLE, expected_version, fields)
        return f"Updated project {fmt.project_line(p)} (version {p['version']})"

    def close(self) -> None:
        self._client.close()
