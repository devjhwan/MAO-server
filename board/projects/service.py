"""Projects: shared context, repositories and the human-confirmed goal and strategy."""

import json
import sqlite3
from typing import Any

from board.auth.context import require_human
from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import check_version, dumps, set_columns
from board.events.service import diff, record
from board.projects.inbox import check_not_reserved
from board.projects.models import ProjectCreate, ProjectPatch

HUMAN_FIELDS = ("goal", "strategy", "feedback")  # docs/design/workflow-model.md 8


def repos(conn: sqlite3.Connection, project_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT name, path, default_branch, setup, test_command FROM project_repos WHERE project_id = ? ORDER BY position",
        (project_id,),
    ).fetchall()
    return [{**dict(r), "setup": json.loads(r["setup"])} for r in rows]


def _row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    project = dict(row)
    project["conventions"] = json.loads(project["conventions"])
    project["repos"] = repos(conn, project["id"])
    project["workflows"] = {
        r[0]: r[1] for r in conn.execute(
            "SELECT state, COUNT(*) FROM workflows WHERE project_id = ? GROUP BY state", (project["id"],)
        )
    }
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
    return _row(conn, row)


def list_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_row(conn, r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]


def _insert_repo(conn: sqlite3.Connection, project_id: str, r: dict[str, Any], position: int) -> None:
    conn.execute(
        "INSERT INTO project_repos (project_id, name, path, default_branch, setup, test_command, position)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project_id, r["name"], r["path"], r.get("default_branch"), dumps(r.get("setup") or []),
         r.get("test_command") or "", position),
    )


def write_repos(conn: sqlite3.Connection, project_id: str, items: list[dict[str, Any]]) -> None:
    conn.execute("DELETE FROM project_repos WHERE project_id = ?", (project_id,))
    for i, r in enumerate(items):
        _insert_repo(conn, project_id, r, i)


def add_repo(conn: sqlite3.Connection, project_id: str, repo: dict[str, Any]) -> None:
    """Append one repository (approved `repo` request naming a new one)."""
    pos = conn.execute(
        "SELECT COALESCE(MAX(position) + 1, 0) FROM project_repos WHERE project_id = ?", (project_id,)
    ).fetchone()[0]
    _insert_repo(conn, project_id, repo, pos)


def create_project(conn: sqlite3.Connection, body: ProjectCreate, actor: str | None) -> dict[str, Any]:
    if _exists(conn, body.id):
        raise ApiError(409, "PROJECT_EXISTS", f"project {body.id} already exists", field="id")
    owner = conn.execute("SELECT id FROM projects WHERE key = ?", (body.key,)).fetchone()
    if owner is not None:
        raise ApiError(
            409, "PROJECT_KEY_EXISTS", f"key {body.key} is already used by project {owner['id']}",
            field="key", project_id=owner["id"],
        )
    if any(getattr(body, f) for f in HUMAN_FIELDS):
        require_human("setting a project's goal, strategy or feedback")
    ts = now()
    conn.execute(
        "INSERT INTO projects (id, key, name, context, conventions, goal, strategy, feedback, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (body.id, body.key, body.name, body.context, dumps(body.conventions), body.goal, body.strategy,
         body.feedback, ts, ts),
    )
    write_repos(conn, body.id, body.model_dump()["repos"])
    record(conn, "project", body.id, "created", actor, project_id=body.id, version=1)
    return get_project(conn, body.id)


def update_project(conn: sqlite3.Connection, project_id: str, patch: ProjectPatch, actor: str | None) -> dict[str, Any]:
    check_not_reserved(project_id)
    project = get_project(conn, project_id)
    check_version(project, patch.expected_version)
    data = patch.model_dump()
    new = {f: data[f] for f in patch.model_fields_set - {"expected_version"} if project[f] != data[f]}
    if not new:
        return project
    if set(new) & set(HUMAN_FIELDS):
        require_human("changing a project's goal, strategy or feedback")
    if "repos" in new:
        write_repos(conn, project_id, new["repos"])
    cols = {f: dumps(v) if f == "conventions" else v for f, v in new.items() if f != "repos"}
    if cols:
        set_columns(conn, "projects", project_id, cols)
    else:
        conn.execute("UPDATE projects SET version = version + 1, updated_at = ? WHERE id = ?", (now(), project_id))
    after = get_project(conn, project_id)
    record(conn, "project", project_id, "updated", actor, project_id=project_id, version=after["version"],
           changes=diff(project, after, list(new)))
    return after


def delete_project(conn: sqlite3.Connection, project_id: str, expected_version: int | None) -> None:
    check_not_reserved(project_id)
    check_version(get_project(conn, project_id), expected_version)
    n = conn.execute("SELECT COUNT(*) FROM workflows WHERE project_id = ?", (project_id,)).fetchone()[0]
    if n:
        raise ApiError(409, "PROJECT_HAS_WORKFLOWS", f"project {project_id} still has {n} workflow(s)", workflows=n)
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
