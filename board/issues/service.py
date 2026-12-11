"""Issues: work still to do (a problem, an improvement, an idea). Jobs hand it to sessions.

    open -> closed (done / dropped) -> open again with reopen
"""

import json
import math
import sqlite3

from board.core.clock import now
from board.core.errors import ApiError
from board.issues.models import IssueClose, IssueCreate, IssuePatch, IssueQuery
from board.projects.service import get_project


def _issue(row: sqlite3.Row) -> dict:
    return {**dict(row), "project_ids": json.loads(row["project_ids"])}


def get_issue(conn: sqlite3.Connection, issue_id: int) -> dict:
    row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if row is None:
        raise ApiError(404, "ISSUE_NOT_FOUND", f"issue {issue_id} not found")
    return _issue(row)


def get_details(conn: sqlite3.Connection, issue_id: int) -> dict:
    issue = get_issue(conn, issue_id)
    issue["jobs"] = [dict(r) for r in conn.execute("SELECT id, title, state FROM jobs WHERE issue_id = ? ORDER BY id",
                                                   (issue_id,))]
    return issue


def check_link(conn: sqlite3.Connection, issue_id: int, project_id: str) -> None:
    """A job may be linked only to an issue that concerns its project."""
    if project_id not in get_issue(conn, issue_id)["project_ids"]:
        raise ApiError(400, "ISSUE_OF_OTHER_PROJECT", f"issue {issue_id} does not concern project {project_id}")


def list_issues(conn: sqlite3.Connection, query: IssueQuery) -> dict:
    where, params = "WHERE 1", []
    if query.project_id is not None:
        where += " AND EXISTS (SELECT 1 FROM json_each(issues.project_ids) WHERE value = ?)"
        params.append(query.project_id)
    if query.state is not None:
        where += " AND state = ?"
        params.append(query.state)
    if query.q:
        where += " AND instr(lower(title || char(10) || body), lower(?))"
        params.append(query.q)
    total = conn.execute(f"SELECT COUNT(*) FROM issues {where}", params).fetchone()[0]
    offset = (query.page - 1) * query.size
    contents = [] if offset >= total else [  # a far page's offset may not fit in an SQLite integer
        _issue(r) for r in conn.execute(f"SELECT * FROM issues {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                                        [*params, query.size, offset])]
    return {"contents": contents, "page": query.page, "size": query.size, "content_length": len(contents),
            "total_length": total, "total_pages": math.ceil(total / query.size)}


def create_issue(conn: sqlite3.Connection, body: IssueCreate) -> dict:
    for project_id in body.project_ids:
        get_project(conn, project_id)
    ts = now()
    issue_id = conn.execute(
        "INSERT INTO issues (project_ids, title, body, state, created_at, updated_at) VALUES (?, ?, ?, 'open', ?, ?)",
        (json.dumps(body.project_ids), body.title, body.body, ts, ts),
    ).lastrowid
    return get_issue(conn, issue_id)


def update_issue(conn: sqlite3.Connection, issue_id: int, patch: IssuePatch) -> dict:
    issue = get_issue(conn, issue_id)
    new = patch.model_dump(exclude_unset=True)
    if "project_ids" in new:
        for project_id in new["project_ids"]:
            get_project(conn, project_id)
        removed = set(issue["project_ids"]) - set(new["project_ids"])
        linked = conn.execute(
            f"SELECT id, project_id FROM jobs WHERE issue_id = ? AND project_id IN ({','.join('?' * len(removed))})"
            " ORDER BY id", (issue_id, *removed)).fetchone()
        if linked is not None:
            raise ApiError(409, "ISSUE_PROJECT_IN_USE",
                           f"job {linked['id']} of project {linked['project_id']} is linked to issue {issue_id}")
        new["project_ids"] = json.dumps(new["project_ids"])
    if new:
        sets = ", ".join(f"{column} = ?" for column in new)  # column names are model field names
        conn.execute(f"UPDATE issues SET {sets}, updated_at = ? WHERE id = ?", (*new.values(), now(), issue_id))
    return get_issue(conn, issue_id)


def close_issue(conn: sqlite3.Connection, issue_id: int, body: IssueClose) -> dict:
    if get_issue(conn, issue_id)["state"] == "closed":
        raise ApiError(409, "WRONG_STATE", f"issue {issue_id} is already closed")
    active = conn.execute("SELECT id, state FROM jobs WHERE issue_id = ? AND state IN ('queued', 'running', 'checking')"
                          " ORDER BY id", (issue_id,)).fetchone()
    if active is not None:
        raise ApiError(409, "ISSUE_HAS_ACTIVE_JOB", f"job {active['id']} of issue {issue_id} is {active['state']}")
    ts = now()
    conn.execute("UPDATE issues SET state = 'closed', close_reason = ?, closed_at = ?, updated_at = ? WHERE id = ?",
                 (body.reason, ts, ts, issue_id))
    return get_issue(conn, issue_id)


def reopen_issue(conn: sqlite3.Connection, issue_id: int) -> dict:
    if get_issue(conn, issue_id)["state"] == "open":
        raise ApiError(409, "WRONG_STATE", f"issue {issue_id} is open")
    conn.execute("UPDATE issues SET state = 'open', close_reason = NULL, closed_at = NULL, updated_at = ? WHERE id = ?",
                 (now(), issue_id))
    return get_issue(conn, issue_id)

