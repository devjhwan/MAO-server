"""Projects: one GitHub repository and the routine that works on it."""

import json
import sqlite3

from board.core.clock import now
from board.core.errors import ApiError
from board.core.events import of_item, record
from board.projects.models import ProjectCreate, ProjectPatch


def _project(row: sqlite3.Row) -> dict:
    return {**dict(row), "checks": json.loads(row["checks"]), "qa": bool(row["qa"])}


def get_project(conn: sqlite3.Connection, project_id: str) -> dict:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise ApiError(404, "PROJECT_NOT_FOUND", f"project {project_id} not found")
    return _project(row)


def get_details(conn: sqlite3.Connection, project_id: str) -> dict:
    return {**get_project(conn, project_id), "events": of_item(conn, "project", project_id)}


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    return [_project(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]


def create_project(conn: sqlite3.Connection, body: ProjectCreate) -> dict:
    if body.staging_branch == body.main_branch:
        raise ApiError(400, "SAME_BRANCH", "staging_branch and main_branch must differ")
    try:
        conn.execute(
            "INSERT INTO projects (id, name, repo, routine_id, staging_branch, main_branch, checks, qa, description,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (body.id, body.name, body.repo, body.routine_id, body.staging_branch, body.main_branch,
             json.dumps(body.checks), body.qa, body.description, now()),
        )
    except sqlite3.IntegrityError:
        raise ApiError(409, "PROJECT_EXISTS", "a project with this id or repo already exists") from None
    record(conn, "project", body.id, "created")
    return get_project(conn, body.id)


def update_project(conn: sqlite3.Connection, project_id: str, patch: ProjectPatch) -> dict:
    get_project(conn, project_id)
    new = patch.model_dump(exclude_unset=True)
    for column, value in new.items():  # column names are model field names
        conn.execute(f"UPDATE projects SET {column} = ? WHERE id = ?",
                     (json.dumps(value) if column == "checks" else value, project_id))
    if new:
        record(conn, "project", project_id, "updated", json.dumps(new, ensure_ascii=False))
    return get_project(conn, project_id)
