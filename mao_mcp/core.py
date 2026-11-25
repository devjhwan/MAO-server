"""Tool logic, independent of MCP registration so it can be tested directly.

Every public method returns the tool's result text, or raises ToolFailure whose
text is the tool's error result.
"""

import logging
import threading
from dataclasses import dataclass
from typing import Any

from mao_mcp import fmt
from mao_mcp.client import MaoClient, MaoError
from mao_mcp.config import Settings

log = logging.getLogger("mao_mcp")


class ToolFailure(Exception):
    """A tool error result for the agent (no traceback)."""

    def __init__(self, text: str, code: str | None = None) -> None:
        super().__init__(text)
        self.text = text
        self.code = code


def _fail(e: MaoError) -> ToolFailure:
    return ToolFailure(e.to_text(), e.code)


def _drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


@dataclass
class _Held:
    task_id: str
    lease_id: str
    generation: int
    status: str = "IN_PROGRESS"  # IN_PROGRESS = doing the work; REVIEW = reviewing it

    @property
    def reviewing(self) -> bool:
        return self.status == "REVIEW"


class WorkerCore:
    """One task at a time. The wrapper owns the lease: it keeps lease_id, sends
    heartbeats from a background thread and attaches lease_id to every write.
    The LLM never sees lease_id.

    Once a lease is lost, every worker tool returns the "reclaimed" error for the
    rest of this process (one task per session; the session should end).
    """

    def __init__(
        self,
        settings: Settings,
        client: MaoClient | None = None,
        heartbeat_interval: float | None = None,
    ) -> None:
        if not settings.assignee:
            raise ValueError("worker requires an assignee")
        self.settings = settings
        self.assignee = settings.assignee
        self.lease_seconds = settings.lease_seconds
        self.heartbeat_interval = heartbeat_interval or settings.lease_seconds / 3
        self._client = client or MaoClient(settings)
        # Separate connection pool so a slow tool call never delays a heartbeat.
        self._hb_client = MaoClient(settings)
        self._lock = threading.RLock()
        self._held: _Held | None = None
        self._lost: tuple[str, str | None] | None = None  # (task_id, server status)
        self._generation = 0
        self._stop_hb: threading.Event | None = None
        self._hb_thread: threading.Thread | None = None
        self._projects: dict[str, dict[str, Any]] = {}  # project context, fetched once

    # ---------- state ----------

    @property
    def held_task_id(self) -> str | None:
        with self._lock:
            return self._held.task_id if self._held else None

    @property
    def lease_lost(self) -> bool:
        with self._lock:
            return self._lost is not None

    def _lost_error(self) -> ToolFailure:
        task_id, status = self._lost  # type: ignore[misc]
        now = f" It is now {status}." if status else ""
        return ToolFailure(
            f"ERROR LEASE_LOST: Task {task_id} was reclaimed (lease lost).{now} "
            "Stop working on it, discard partial work, do not complete it.",
            "LEASE_LOST",
        )

    def _check_lost(self) -> None:
        if self._lost is not None:
            raise self._lost_error()

    def _mark_lost(self, task_id: str, status: str | None, generation: int | None = None) -> bool:
        """Record lease loss. With `generation`, only if that hold is still current."""
        with self._lock:
            if self._held is None or self._held.task_id != task_id:
                return False
            if generation is not None and self._held.generation != generation:
                return False
            log.warning("lease lost for %s (status=%s)", task_id, status)
            self._lost = (task_id, status)
            self._clear()
            return True

    def _hold(self, task: dict[str, Any]) -> None:
        self._generation += 1
        self._held = _Held(task["id"], task["lease_id"], self._generation, task["status"])
        stop = threading.Event()
        self._stop_hb = stop
        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, args=(self._held, stop),
            name=f"mao-heartbeat-{task['id']}", daemon=True,
        )
        self._hb_thread.start()

    def _clear(self) -> None:
        self._held = None
        self._generation += 1
        if self._stop_hb is not None:
            self._stop_hb.set()
        self._stop_hb = None
        self._hb_thread = None

    def _is_lease_error(self, e: MaoError) -> bool:
        return e.code == "LEASE_LOST" or e.status_code == 404

    # ---------- heartbeat ----------

    def _heartbeat_loop(self, held: _Held, stop: threading.Event) -> None:
        while not stop.wait(self.heartbeat_interval):
            if not self.heartbeat_once(held):
                return

    def heartbeat_once(self, held: _Held | None = None) -> bool:
        """Send one heartbeat. Returns False when heartbeating should stop."""
        if held is None:
            with self._lock:
                held = self._held
            if held is None:
                return False
        try:
            self._hb_client.heartbeat(held.task_id, held.lease_id, self.lease_seconds)
        except MaoError as e:
            if self._is_lease_error(e):
                self._mark_lost(held.task_id, e.extra.get("status"), held.generation)
                return False
            # Transient (network, 5xx) or unexpected: keep the lease locally, retry next tick.
            log.warning("heartbeat for %s failed, will retry: %s", held.task_id, e)
            return True
        with self._lock:
            return self._held is not None and self._held.generation == held.generation

    # ---------- tools ----------

    def claim_next(self) -> str:
        with self._lock:
            self._check_lost()
            if self._held is not None:
                task = self._fresh(self._held)
                return (
                    f"You already hold {task['id']}; finish it (complete/release/add_blocker) "
                    f"before claiming another. Current task:\n{self._view(task)}"
                )
            try:
                task = self._client.claim_next(self.assignee, self.lease_seconds, self.settings.project)
            except MaoError as e:
                raise _fail(e) from None
            if task is None:
                scope = f" in project '{self.settings.project}'" if self.settings.project else ""
                return f"No task available for assignee '{self.assignee}'{scope}."
            self._hold(task)
            log.info("claimed %s (%s)", task["id"], task["status"])
            if task["status"] == "REVIEW":
                return (
                    f"Claimed {task['id']} for REVIEW. Approve with complete(), or reject with "
                    f"request_changes(notes).\n{self._view(task)}"
                )
            return f"Claimed {task['id']}. Work on it, then call complete or release.\n{self._view(task)}"

    def current_task(self) -> str:
        with self._lock:
            self._check_lost()
            if self._held is None:
                return "No task held."
            return self._view(self._fresh(self._held))

    def _view(self, task: dict[str, Any]) -> str:
        """Worker view of `task` plus a summary of each task in its `depends`.

        A failed lookup is reported on that entry only; it never fails the tool.
        """
        results = []
        for dep_id in task.get("depends") or []:
            try:
                results.append(fmt.dependency_summary(self._client.get_task(dep_id)))
            except MaoError as e:
                results.append({"id": dep_id, "error": e.code})
        return fmt.worker_task(task, results, self._project(task.get("project_id")))

    def _project(self, project_id: str | None) -> dict[str, Any] | None:
        if not project_id:
            return None
        if project_id not in self._projects:
            try:
                self._projects[project_id] = fmt.project_view(self._client.get_project(project_id))
            except MaoError as e:
                return {"id": project_id, "error": e.code}  # never fails the tool
        return self._projects[project_id]

    def _fresh(self, held: _Held) -> dict[str, Any]:
        """GET the held task; detect loss of the lease (reclaimed, paused, deleted)."""
        try:
            task = self._client.get_task(held.task_id)
        except MaoError as e:
            if e.status_code == 404:
                self._mark_lost(held.task_id, "deleted")
                raise self._lost_error() from None
            raise _fail(e) from None
        if task["status"] != held.status or task.get("lease_id") != held.lease_id:
            self._mark_lost(held.task_id, task["status"])
            raise self._lost_error()
        return task

    def _require_held(self) -> _Held:
        self._check_lost()
        if self._held is None:
            raise ToolFailure("ERROR NO_TASK: you hold no task; call claim_next first.", "NO_TASK")
        return self._held

    def _status_write(self, held: _Held, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._client.change_status(held.task_id, {**body, "lease_id": held.lease_id})
        except MaoError as e:
            if self._is_lease_error(e):
                self._mark_lost(held.task_id, e.extra.get("status") or ("deleted" if e.status_code == 404 else None))
                raise self._lost_error() from None
            raise _fail(e) from None

    def complete(self, artifacts: list[str] | None = None) -> str:
        """Finish the work (DONE, or REVIEW if the task has a reviewer), or approve a review.

        Artifacts are sent only when given, so approving keeps the worker's artifacts.
        """
        with self._lock:
            held = self._require_held()
            body: dict[str, Any] = {"to": "DONE"}
            if artifacts:
                body["artifacts"] = list(artifacts)
            task = self._status_write(held, body)
            self._clear()
            log.info("completed %s -> %s", held.task_id, task["status"])
            n = len(task.get("artifacts") or [])
            if held.reviewing:
                return f"Approved {held.task_id}; it is DONE. You hold no task now."
            if task["status"] == "REVIEW":
                return (
                    f"{held.task_id} is in REVIEW for '{task.get('reviewer')}' "
                    f"({n} artifact(s) recorded). You hold no task now."
                )
            return f"{held.task_id} is DONE ({n} artifact(s) recorded). You hold no task now."

    def request_changes(self, notes: str) -> str:
        """Reject the review you hold: the task returns to its assignee with `notes`."""
        with self._lock:
            held = self._require_held()
            if not held.reviewing:
                raise ToolFailure(
                    "ERROR NOT_REVIEWING: request_changes is only for a task you claimed for REVIEW.",
                    "NOT_REVIEWING",
                )
            task = self._status_write(held, {"to": "TODO", "review_notes": notes})
            self._clear()
            log.info("requested changes on %s", held.task_id)
            return (
                f"Requested changes on {held.task_id}; it is back with '{task.get('assignee')}' "
                f"(now {task['status']}). You hold no task now."
            )

    def release(self, reason: str) -> str:
        with self._lock:
            held = self._require_held()
            # A review release keeps the task queued for review; work goes back to TODO.
            task = self._status_write(held, {"to": "REVIEW" if held.reviewing else "TODO"})
            self._clear()
            # The server has no comment field; the reason lives only here and in the log.
            log.info("released %s: %s", held.task_id, reason)
            return (
                f"Released {held.task_id} (now {task['status']}). Reason (not stored on the server): "
                f"{reason}\nYou hold no task now."
            )

    def add_blocker(
        self,
        goal: str,
        assignee: str,
        context: str = "",
        priority: str | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> str:
        with self._lock:
            held = self._require_held()
            if held.reviewing:
                raise ToolFailure(
                    "ERROR IN_REVIEW: a task under review can't get blockers; use "
                    "request_changes(notes) or release(reason).",
                    "IN_REVIEW",
                )
            body = _drop_none({
                "goal": goal, "assignee": assignee, "context": context, "priority": priority,
                "acceptance_criteria": list(acceptance_criteria or []),
                "dependents": [held.task_id],
            })
            try:
                blocker = self._client.create_task(body)
            except MaoError as e:
                if e.code == "UNKNOWN_DEPENDENT":  # held task was deleted
                    self._mark_lost(held.task_id, "deleted")
                    raise self._lost_error() from None
                raise _fail(e) from None
            # The server moved the held task to PAUSED and dropped its lease.
            self._clear()
            log.info("added blocker %s for %s; %s paused", blocker["id"], held.task_id, held.task_id)
            return (
                f"Created blocker {fmt.task_line(blocker)}.\n"
                f"Your task {held.task_id} is paused until {blocker['id']} is done; stop working on it. "
                "You hold no task now."
            )

    def close(self) -> None:
        with self._lock:
            self._clear()
        self._client.close()
        self._hb_client.close()


class OrchestratorCore:
    """Board management. No leases: status changes omit lease_id."""

    UPDATABLE = (
        "goal", "priority", "context", "assignee", "reviewer", "input_files", "constraints",
        "depends", "acceptance_criteria", "artifacts",
    )

    def __init__(self, settings: Settings, client: MaoClient | None = None) -> None:
        self.settings = settings
        self._client = client or MaoClient(settings)

    def _call(self, fn, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except MaoError as e:
            raise _fail(e) from None

    def create_task(
        self,
        goal: str,
        assignee: str,
        project_id: str | None = None,
        context: str = "",
        priority: str | None = None,
        input_files: list[str] | None = None,
        constraints: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        depends: list[str] | None = None,
        reviewer: str | None = None,
    ) -> str:
        body = _drop_none({
            "goal": goal, "assignee": assignee, "project_id": project_id, "context": context,
            "priority": priority, "reviewer": reviewer,
            "input_files": list(input_files or []), "constraints": list(constraints or []),
            "acceptance_criteria": list(acceptance_criteria or []), "depends": list(depends or []),
        })
        t = self._call(self._client.create_task, body)
        return f"Created {fmt.task_line(t, with_status=True)}"

    def list_tasks(
        self, status: str | None = None, assignee: str | None = None, priority: str | None = None,
        reviewer: str | None = None, project_id: str | None = None,
    ) -> str:
        params = _drop_none({
            "status": status, "assignee": assignee, "priority": priority, "reviewer": reviewer,
            "project_id": project_id,
        })
        return fmt.task_list(self._call(self._client.list_tasks, **params))

    def get_task(self, task_id: str) -> str:
        return fmt.full_task(self._call(self._client.get_task, task_id))

    def get_board(self, project_id: str | None = None) -> str:
        return fmt.board(self._call(self._client.board, project_id))

    # ---------- projects ----------

    PROJECT_UPDATABLE = (
        "name", "repo_path", "default_branch", "context", "setup", "test_command", "conventions",
    )

    def list_projects(self) -> str:
        return fmt.project_list(self._call(self._client.list_projects))

    def get_project(self, project_id: str) -> str:
        return fmt.full_project(self._call(self._client.get_project, project_id))

    def create_project(
        self,
        id: str,
        name: str,
        repo_path: str,
        default_branch: str | None = None,
        context: str = "",
        setup: list[str] | None = None,
        test_command: str = "",
        conventions: list[str] | None = None,
    ) -> str:
        body = _drop_none({
            "id": id, "name": name, "repo_path": repo_path, "default_branch": default_branch,
            "context": context, "setup": list(setup or []), "test_command": test_command,
            "conventions": list(conventions or []),
        })
        return f"Created project {fmt.project_line(self._call(self._client.create_project, body))}"

    def update_project(self, project_id: str, expected_version: int | None = None, **fields: Any) -> str:
        unknown = set(fields) - set(self.PROJECT_UPDATABLE)
        if unknown:
            raise ToolFailure(
                f"ERROR VALIDATION_ERROR: not updatable: {', '.join(sorted(unknown))}", "VALIDATION_ERROR"
            )
        body = _drop_none({**fields, "expected_version": expected_version})
        if not set(body) - {"expected_version"}:
            raise ToolFailure("ERROR VALIDATION_ERROR: no fields to update", "VALIDATION_ERROR")
        p = self._call(self._client.update_project, project_id, body)
        return f"Updated project {fmt.project_line(p)} (version {p['version']})"

    def task_history(self, task_id: str) -> str:
        events = self._call(self._client.history, task_id)
        return "\n".join(fmt.event_line(e) for e in events) or "(no history)"

    def update_task(self, task_id: str, expected_version: int | None = None, **fields: Any) -> str:
        unknown = set(fields) - set(self.UPDATABLE)
        if unknown:
            raise ToolFailure(
                f"ERROR VALIDATION_ERROR: not updatable: {', '.join(sorted(unknown))}", "VALIDATION_ERROR"
            )
        body = _drop_none({**fields, "expected_version": expected_version})
        if not set(body) - {"expected_version"}:
            raise ToolFailure("ERROR VALIDATION_ERROR: no fields to update", "VALIDATION_ERROR")
        t = self._call(self._client.update_task, task_id, body)
        return f"Updated {fmt.task_line(t, with_status=True)} (version {t['version']})"

    def change_status(
        self, task_id: str, to: str, assignee: str | None = None,
        expected_version: int | None = None, review_notes: str | None = None,
    ) -> str:
        body = _drop_none({
            "to": to, "assignee": assignee, "expected_version": expected_version,
            "review_notes": review_notes,
        })
        t = self._call(self._client.change_status, task_id, body)
        return f"{fmt.task_line(t, with_status=True)} (version {t['version']})"

    def events(self, after: int | None = None, limit: int = 50) -> str:
        evs = self._call(self._client.events, after=after or 0, limit=limit)
        if not evs:
            return f"(no events after {after or 0})"
        lines = [fmt.event_line(e) for e in evs]
        lines.append(f"next: events(after={evs[-1]['id']})")
        return "\n".join(lines)

    def close(self) -> None:
        self._client.close()
