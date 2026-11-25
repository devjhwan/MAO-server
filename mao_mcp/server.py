"""MCP server registration: exposes WorkerCore or OrchestratorCore as tools by MAO_ROLE."""

import functools
from typing import Any, Callable, Literal

import anyio

try:  # mcp >= 2: FastMCP was renamed to MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]

from mao_mcp.config import Settings
from mao_mcp.common import ToolFailure
from mao_mcp.orchestrator import OrchestratorCore
from mao_mcp.worker import WorkerCore

Priority = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
Status = Literal["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]

WORKER_TOOLS = (
    "claim_next", "current_task", "complete", "request_changes", "release", "add_blocker",
)
ORCHESTRATOR_TOOLS = (
    "create_task", "list_tasks", "get_task", "get_board", "task_history",
    "update_task", "change_status", "events",
    "list_projects", "get_project", "create_project", "update_project",
    "get_dispatcher", "set_dispatcher",
)


async def _run(fn: Callable[..., str], *args: Any, **kwargs: Any) -> str:
    """Run blocking core logic off the event loop; map failures to tool errors."""
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except ToolFailure as e:
        raise ToolError(e.text) from None


def build_server(settings: Settings, core: Any = None) -> tuple[Any, Any]:
    """Return (mcp_server, core). Pass `core` to inject a preconfigured one (tests)."""
    if settings.role == "worker":
        core = core or WorkerCore(settings)
        server = _Server(
            name="mao-worker",
            instructions=(
                f"MAO task board, worker '{settings.assignee}'"
                + (f" in project '{settings.project}'" if settings.project else "")
                + ". Call claim_next to get one task, "
                "do it, then complete (with artifacts) or release. If blocked, add_blocker. "
                "A task claimed for REVIEW is approved with complete or rejected with "
                "request_changes. If any tool says the lease was lost, stop working on that task."
            ),
        )
        _register_worker(server, core)
    else:
        core = core or OrchestratorCore(settings)
        server = _Server(
            name="mao-orchestrator",
            instructions=(
                "MAO task board, orchestrator: register projects, create, inspect and manage "
                "tasks for workers across projects."
            ),
        )
        _register_orchestrator(server, core)
    return server, core


def _register_worker(server: Any, core: WorkerCore) -> None:
    @server.tool()
    async def claim_next() -> str:
        """Claim your next task (highest priority first): work to do, or a review.

        Returns the task (id, status, goal, context, input_files, constraints,
        acceptance_criteria, depends, depends_results, artifacts, review_notes after
        a rejection) or says no task is available. status REVIEW means you review
        the work in `artifacts`. `project` holds the project's shared context (repo,
        setup commands, test command, conventions). You can hold only one task; if you
        already hold one, it is returned instead.
        """
        return await _run(core.claim_next)

    @server.tool()
    async def current_task() -> str:
        """Show the task you currently hold (fresh from the server), or 'No task held.'"""
        return await _run(core.current_task)

    @server.tool()
    async def complete(artifacts: list[str] = []) -> str:
        """Finish your task (it goes to REVIEW if it has a reviewer), or approve the
        review you hold.

        artifacts: where the results are (absolute paths or URIs like https://, file://).
        Omit when approving a review.
        """
        return await _run(core.complete, artifacts)

    @server.tool()
    async def request_changes(notes: str) -> str:
        """Reject the review you hold; the task goes back to its assignee.

        notes: what to fix, <=600 bytes, e.g. "api.py:42: no error handling -> return 400".
        """
        return await _run(core.request_changes, notes)

    @server.tool()
    async def release(reason: str) -> str:
        """Give your task back without finishing it (work -> TODO; a review stays queued).

        reason: why you are releasing it (returned to you and logged; not stored on the server).
        """
        return await _run(core.release, reason)

    @server.tool()
    async def add_blocker(
        goal: str,
        assignee: str,
        context: str = "",
        priority: Priority | None = None,
        acceptance_criteria: list[str] = [],
    ) -> str:
        """Create a prerequisite task that your current task must wait for.

        Your task is PAUSED until the new task is DONE, and you no longer hold it:
        stop working on it after this call. goal: one line, <=150 bytes.
        assignee: worker/role that should do the blocker. Priority defaults to
        inheriting yours.
        """
        return await _run(core.add_blocker, goal, assignee, context, priority, acceptance_criteria)


def _register_orchestrator(server: Any, core: OrchestratorCore) -> None:
    @server.tool()
    async def create_task(
        goal: str,
        assignee: str,
        project_id: str | None = None,
        context: str = "",
        priority: Priority | None = None,
        input_files: list[str] = [],
        constraints: list[str] = [],
        acceptance_criteria: list[str] = [],
        depends: list[str] = [],
        reviewer: str | None = None,
    ) -> str:
        """Create a task. goal: one line <=150B; assignee: worker name or role (required);
        project_id: project it belongs to (workers of that project claim it); context <=600B; input_files: absolute paths; depends: task IDs it waits for;
        reviewer: role that must approve it (complete then goes to REVIEW, not DONE)."""
        return await _run(
            core.create_task, goal, assignee, project_id, context, priority,
            input_files, constraints, acceptance_criteria, depends, reviewer,
        )

    @server.tool()
    async def list_tasks(
        status: Status | None = None, assignee: str | None = None, priority: Priority | None = None,
        reviewer: str | None = None, project_id: str | None = None,
    ) -> str:
        """List tasks (one line each: id <project> status [effective priority] assignee: goal), filtered."""
        return await _run(core.list_tasks, status, assignee, priority, reviewer, project_id)

    @server.tool()
    async def get_task(task_id: str) -> str:
        """Get all fields of one task (including version for expected_version)."""
        return await _run(core.get_task, task_id)

    @server.tool()
    async def get_board(project_id: str | None = None) -> str:
        """Board by status column, each ordered by effective priority. project_id: one project only."""
        return await _run(core.get_board, project_id)

    @server.tool()
    async def get_dispatcher() -> str:
        """Dispatcher status: the on/off switch, whether the dispatcher process is
        running, and the workers it is running now."""
        return await _run(core.get_dispatcher)

    @server.tool()
    async def set_dispatcher(enabled: bool) -> str:
        """Turn automatic worker starts on or off. While on, the dispatcher starts a
        worker whenever a project has claimable work for a role (uses the user's
        Claude usage). Off: running workers finish their task; no new ones start."""
        return await _run(core.set_dispatcher, enabled)

    @server.tool()
    async def list_projects() -> str:
        """Registered projects (id: name (repo path))."""
        return await _run(core.list_projects)

    @server.tool()
    async def get_project(project_id: str) -> str:
        """All fields of a project (including version for expected_version)."""
        return await _run(core.get_project, project_id)

    @server.tool()
    async def create_project(
        id: str,
        name: str,
        repo_path: str,
        default_branch: str | None = None,
        context: str = "",
        setup: list[str] = [],
        test_command: str = "",
        conventions: list[str] = [],
    ) -> str:
        """Register a project. Every worker gets these fields with each task of it.

        id: slug [a-z0-9-], <=32 chars; repo_path: absolute path of its git repo;
        default_branch: base for worker branches (omit = repo HEAD); context <=1000B:
        what it is, layout, where things live; setup: commands that prepare a fresh
        checkout (<=500B total); test_command <=200B; conventions: rules (<=600B total).
        """
        return await _run(
            core.create_project, id, name, repo_path, default_branch, context, setup,
            test_command, conventions,
        )

    @server.tool()
    async def update_project(
        project_id: str,
        name: str | None = None,
        repo_path: str | None = None,
        default_branch: str | None = None,
        context: str | None = None,
        setup: list[str] | None = None,
        test_command: str | None = None,
        conventions: list[str] | None = None,
        expected_version: int | None = None,
    ) -> str:
        """Partially update a project; only the given fields change."""
        fields = {
            "name": name, "repo_path": repo_path, "default_branch": default_branch,
            "context": context, "setup": setup, "test_command": test_command,
            "conventions": conventions,
        }
        return await _run(core.update_project, project_id, expected_version=expected_version, **fields)

    @server.tool()
    async def task_history(task_id: str) -> str:
        """Change history of a task (also works for deleted tasks)."""
        return await _run(core.task_history, task_id)

    @server.tool()
    async def update_task(
        task_id: str,
        goal: str | None = None,
        priority: Priority | None = None,
        context: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        input_files: list[str] | None = None,
        constraints: list[str] | None = None,
        depends: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        artifacts: list[str] | None = None,
        expected_version: int | None = None,
    ) -> str:
        """Partially update a task; only the given fields change. Status is changed
        with change_status. expected_version: fail with VERSION_CONFLICT if it differs."""
        fields = {
            "goal": goal, "priority": priority, "context": context, "assignee": assignee,
            "reviewer": reviewer, "input_files": input_files, "constraints": constraints, "depends": depends,
            "acceptance_criteria": acceptance_criteria, "artifacts": artifacts,
        }
        return await _run(core.update_task, task_id, expected_version=expected_version, **fields)

    @server.tool()
    async def change_status(
        task_id: str, to: Status, assignee: str | None = None, expected_version: int | None = None,
        review_notes: str | None = None,
    ) -> str:
        """Change status manually: reopen (DONE->TODO), release (IN_PROGRESS/PAUSED->TODO),
        complete, start, approve (REVIEW->DONE), reject (REVIEW->TODO, needs review_notes),
        resubmit existing work for review (TODO->REVIEW, needs reviewer + artifacts).
        assignee: reassign at the same time. WAITING/PAUSED are automatic."""
        return await _run(core.change_status, task_id, to, assignee, expected_version, review_notes)

    @server.tool()
    async def events(after: int | None = None, limit: int = 50) -> str:
        """Board-wide event feed after event id `after` (poll with the returned next id)."""
        return await _run(core.events, after, limit)
