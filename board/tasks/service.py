"""Creating, editing and deleting tasks."""

import sqlite3
from enum import Enum
from typing import Any

from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import check_version, dumps, ph
from board.projects.service import require_project
from board.tasks.events import record
from board.tasks.graph import (
    check_same_project, pending_deps, sync_waiting, update, validate_dependents, validate_depends, write_depends,
)
from board.tasks.ids import allocate, resolve_many
from board.statuses.models import Kind
from board.statuses.service import StatusSet
from board.tasks.models import JSON_FIELDS, TASK_FIELDS, TaskCreate, TaskPatch
from board.tasks.queries import get_task, load


def _resolve_project(conn: sqlite3.Connection, body: TaskCreate) -> str:
    """The new task's project: given, or inherited from `dependents` (a blocker or
    escalation belongs to the project of the task it unblocks). Every task has one."""
    if body.project_id is not None:
        require_project(conn, body.project_id)
        return body.project_id
    if not body.dependents:
        raise ApiError(422, "PROJECT_REQUIRED", 'project_id is required (use "inbox" only if no project fits)', field="project_id")
    projects = {r[0] for r in conn.execute(
        f"SELECT project_id FROM tasks WHERE id IN ({ph(len(body.dependents))})", body.dependents,
    )}
    if len(projects) > 1:
        raise ApiError(409, "CROSS_PROJECT_DEPENDENCY", "dependents belong to different projects; pass project_id", field="dependents")
    return next(iter(projects))


def create_task(conn: sqlite3.Connection, body: TaskCreate, actor: str | None) -> dict[str, Any]:
    body = body.model_copy(update={
        "depends": resolve_many(conn, body.depends, "depends"),
        "dependents": resolve_many(conn, body.dependents, "dependents"),
    })
    validate_depends(conn, None, body.depends)
    validate_dependents(conn, body.depends, body.dependents)
    project_id = _resolve_project(conn, body)
    check_same_project(conn, project_id, body.depends, "depends")
    check_same_project(conn, project_id, body.dependents, "dependents")
    pending = pending_deps(conn, body.depends)

    statuses = StatusSet.load(conn)
    status = statuses.waiting if pending else statuses.default(Kind.READY)  # K1

    task_id, num = allocate(conn, project_id)
    ts = now()
    fields = body.model_dump(include={"priority", "assignee", "reviewer", "goal", "context", *JSON_FIELDS} - {"artifacts"})
    values = {
        "id": task_id, "num": num, "project_id": project_id, "status": status,
        **{k: dumps(v) if k in JSON_FIELDS else (v.value if isinstance(v, Enum) else v) for k, v in fields.items()},
        "version": 1, "created_at": ts, "updated_at": ts,
    }
    conn.execute(f"INSERT INTO tasks ({', '.join(values)}) VALUES ({ph(len(values))})", list(values.values()))
    write_depends(conn, task_id, body.depends)
    task = load(conn, task_id)
    changes = {f: [None, task[f]] for f in TASK_FIELDS}
    if body.dependents:
        changes["dependents"] = [None, body.dependents]
    record(conn, task_id, "created", actor, 1, changes, {"pending": pending} if pending else None)

    # Hook the new task in as a dependency of the requested tasks. They are not
    # of kind `done` or `review` (validated), so each becomes `waiting` or `paused`.
    for dependent_id in body.dependents:
        dependent = load(conn, dependent_id)
        update(conn, dependent, {"depends": [*dependent["depends"], task_id]}, event="updated", actor=actor, meta={"trigger": task_id})
        sync_waiting(conn, dependent_id, actor, trigger=task_id)
    return get_task(conn, task_id)


def update_task(conn: sqlite3.Connection, task_id: str, patch: TaskPatch, actor: str | None) -> dict[str, Any]:
    if patch.depends is not None:
        patch = patch.model_copy(update={"depends": resolve_many(conn, patch.depends, "depends")})
    task = load(conn, task_id)
    check_version(task, patch.expected_version)
    values = {
        f: v.value if isinstance(v := getattr(patch, f), Enum) else v
        for f in patch.model_fields_set - {"expected_version"}
    }
    if "depends" in values:
        validate_depends(conn, task_id, values["depends"])
        check_same_project(conn, task["project_id"], values["depends"], "depends")
    if "depends" in update(conn, task, values, event="updated", actor=actor):
        sync_waiting(conn, task_id, actor, trigger="depends_updated")
    return get_task(conn, task_id)


def delete_task(conn: sqlite3.Connection, task_id: str, expected_version: int | None, actor: str | None) -> None:
    task = load(conn, task_id)
    check_version(task, expected_version)
    if task["dependents"]:
        raise ApiError(409, "TASK_HAS_DEPENDENTS", f"task is a dependency of: {', '.join(task['dependents'])}", dependents=task["dependents"])
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    record(conn, task_id, "deleted", actor, task["version"], {f: [task[f], None] for f in TASK_FIELDS})
