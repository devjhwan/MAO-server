"""Projects: shared context for every worker of a project's tasks."""

import json
import sqlite3
from typing import Any

from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import check_version, dumps, set_columns
from board.projects.inbox import check_not_reserved
from board.projects.models import ProjectCreate, ProjectPatch

JSON_FIELDS = ("setup", "conventions")


def _row(row: sqlite3.Row) -> dict[str, Any]:
    project = dict(row)
    for f in JSON_FIELDS:
        project[f] = json.loads(project[f])
    return project


def _exists(conn: sqlite3.Connection, project_id: str) -> bool:
    return conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is not None


def require_project(conn: sqlite3.Connection, project_id: str) -> None:
    if not _exists(conn, project_id):
        raise ApiError(422, "UNKNOWN_PROJECT", f"unknown project {project_id}", field="project_id")


def get_project(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise ApiError(404, "PROJECT_NOT_FOUND", f"project {project_id} not found")
    return _row(row)


def list_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_row(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]


def create_project(conn: sqlite3.Connection, body: ProjectCreate) -> dict[str, Any]:
    if _exists(conn, body.id):
        raise ApiError(409, "PROJECT_EXISTS", f"project {body.id} already exists", field="id")
    owner = conn.execute("SELECT id FROM projects WHERE key = ?", (body.key,)).fetchone()
    if owner is not None:
        raise ApiError(
            409, "PROJECT_KEY_EXISTS", f"key {body.key} is already used by project {owner['id']}",
            field="key", project_id=owner["id"],
        )
    values = {k: dumps(v) if k in JSON_FIELDS else v for k, v in body.model_dump().items()}
    ts = now()
    values.update(version=1, created_at=ts, updated_at=ts)
    conn.execute(f"INSERT INTO projects ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", list(values.values()))
    return get_project(conn, body.id)


def update_project(conn: sqlite3.Connection, project_id: str, patch: ProjectPatch) -> dict[str, Any]:
    check_not_reserved(project_id)
    project = get_project(conn, project_id)
    check_version(project, patch.expected_version)
    cols = {
        f: dumps(v) if f in JSON_FIELDS else v
        for f in patch.model_fields_set - {"expected_version"}
        if project[f] != (v := getattr(patch, f))
    }
    if not cols:
        return project
    set_columns(conn, "projects", project_id, cols)
    return get_project(conn, project_id)


def delete_project(conn: sqlite3.Connection, project_id: str, expected_version: int | None) -> None:
    check_not_reserved(project_id)
    check_version(get_project(conn, project_id), expected_version)
    n = conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id = ?", (project_id,)).fetchone()[0]
    if n:
        raise ApiError(409, "PROJECT_HAS_TASKS", f"project {project_id} still has {n} task(s)", tasks=n)
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
