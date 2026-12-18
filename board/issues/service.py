"""Issues: work still to do (a problem, an improvement, an idea). Jobs hand it to sessions.

    open -> closed (done / dropped) -> open again with reopen

Issues form trees: a large issue is the parent, its parts are child issues. A tree is at most MAX_DEPTH levels deep
(a top-level issue is level 1), has no cycles, and has no open issue under a closed one.
"""

import json
import sqlite3

from board.core.clock import now
from board.core.db import row_by_id, storable
from board.core.errors import ApiError
from board.core.events import actor, record
from board.core.pages import page
from board.issues.models import IssueClose, IssueCreate, IssuePatch, IssueQuery
from board.jobs.models import NEEDS_PERSON
from board.projects.service import get_project

MAX_DEPTH = 8
# The actions of a linked job shown in its issue's events, besides checking when it stops for a person to merge.
JOB_ACTIONS = ("queued", "staged", "released", "failed", "cancelled")


def _issue(row: sqlite3.Row) -> dict:
    return {**dict(row), "project_ids": json.loads(row["project_ids"])}


def get_issue(conn: sqlite3.Connection, issue_id: int) -> dict:
    row = row_by_id(conn, "issues", issue_id)
    if row is None:
        raise ApiError(404, "ISSUE_NOT_FOUND", f"issue {issue_id} not found")
    return _issue(row)


def get_details(conn: sqlite3.Connection, issue_id: int) -> dict:
    issue = get_issue(conn, issue_id)
    issue["jobs"] = [dict(r) for r in conn.execute("SELECT id, title, state FROM jobs WHERE issue_id = ? ORDER BY id",
                                                   (issue_id,))]
    issue["children"] = [dict(r) for r in conn.execute(
        "SELECT id, title, state FROM issues WHERE parent_id = ? ORDER BY id", (issue_id,))]
    issue["events"] = [dict(r) for r in conn.execute(
        "SELECT * FROM events WHERE (item_type = 'issue' AND item_id = ?) OR (item_type = 'job' AND item_id IN"
        " (SELECT CAST(id AS TEXT) FROM jobs WHERE issue_id = ?) AND (action IN (?, ?, ?, ?, ?)"
        " OR (action = 'checking' AND substr(detail, 1, ?) = ?))) ORDER BY id",
        (str(issue_id), issue_id, *JOB_ACTIONS, len(NEEDS_PERSON), NEEDS_PERSON))]
    return issue


def list_revisions(conn: sqlite3.Connection, issue_id: int) -> list[dict]:
    get_issue(conn, issue_id)
    return [dict(r) for r in conn.execute(
        "SELECT id, title, actor, at FROM issue_revisions WHERE issue_id = ? ORDER BY id", (issue_id,))]


def get_revision(conn: sqlite3.Connection, issue_id: int, revision_id: int) -> dict:
    get_issue(conn, issue_id)
    row = row_by_id(conn, "issue_revisions", revision_id)
    if row is None or row["issue_id"] != issue_id:
        raise ApiError(404, "REVISION_NOT_FOUND", f"revision {revision_id} of issue {issue_id} not found")
    return dict(row)


def _revise(conn: sqlite3.Connection, issue_id: int, title: str, body: str) -> int:
    """Store the whole title and body after a change; the id of the revision."""
    return conn.execute("INSERT INTO issue_revisions (issue_id, title, body, actor, at) VALUES (?, ?, ?, ?, ?)",
                        (issue_id, title, body, actor(), now())).lastrowid


def _lineage(conn: sqlite3.Connection, issue_id: int) -> list[int]:
    """The issue and its ancestors, nearest first; its length is the level of the issue."""
    return [r[0] for r in conn.execute(
        "WITH RECURSIVE up(id, n) AS (SELECT ?, 0 UNION ALL"
        " SELECT issues.parent_id, up.n + 1 FROM issues JOIN up ON issues.id = up.id WHERE issues.parent_id IS NOT NULL)"
        " SELECT id FROM up ORDER BY n", (issue_id,))]


def _height(conn: sqlite3.Connection, issue_id: int) -> int:
    """Levels in the subtree of the issue: 1 without children."""
    return conn.execute(
        "WITH RECURSIVE down(id, depth) AS (SELECT ?, 1 UNION ALL"
        " SELECT issues.id, down.depth + 1 FROM issues JOIN down ON issues.parent_id = down.id)"
        " SELECT MAX(depth) FROM down", (issue_id,)).fetchone()[0]


def _check_parent(conn: sqlite3.Connection, issue_id: int | None, parent_id: int, is_open: bool) -> None:
    """Refuse to put an issue (None: a new one) with its subtree under parent_id."""
    parent = get_issue(conn, parent_id)
    lineage = _lineage(conn, parent_id)
    if issue_id in lineage:
        raise ApiError(400, "ISSUE_CYCLE", f"issue {issue_id} cannot be under issue {parent_id}: "
                                           f"{'it is the same issue' if issue_id == parent_id else 'that is part of it'}")
    if len(lineage) + (1 if issue_id is None else _height(conn, issue_id)) > MAX_DEPTH:
        raise ApiError(400, "ISSUE_TOO_DEEP", f"under issue {parent_id} the tree would be deeper than {MAX_DEPTH} levels")
    if is_open and parent["state"] == "closed":
        raise ApiError(409, "ISSUE_PARENT_CLOSED", f"an open issue cannot be under issue {parent_id}: it is closed")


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
    if query.parent_id is not None:
        where += " AND parent_id = ?"
        params.append(query.parent_id if storable(query.parent_id) else None)  # = NULL: an id no issue has
    if query.top_level:
        where += " AND parent_id IS NULL"
    return page(conn, "issues", where, params, query, _issue)


def create_issue(conn: sqlite3.Connection, body: IssueCreate) -> dict:
    for project_id in body.project_ids:
        get_project(conn, project_id)
    if body.parent_id is not None:
        _check_parent(conn, None, body.parent_id, is_open=True)
    ts = now()
    issue_id = conn.execute(
        "INSERT INTO issues (project_ids, title, body, state, created_at, updated_at, parent_id)"
        " VALUES (?, ?, ?, 'open', ?, ?, ?)",
        (json.dumps(body.project_ids), body.title, body.body, ts, ts, body.parent_id),
    ).lastrowid
    _revise(conn, issue_id, body.title, body.body)
    record(conn, "issue", issue_id, "created")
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
    if new.get("parent_id") is not None:
        _check_parent(conn, issue_id, new["parent_id"], is_open=issue["state"] == "open")
    if new:
        sets = ", ".join(f"{column} = ?" for column in new)  # column names are model field names
        conn.execute(f"UPDATE issues SET {sets}, updated_at = ? WHERE id = ?", (*new.values(), now(), issue_id))
    after = get_issue(conn, issue_id)
    if (after["title"], after["body"]) != (issue["title"], issue["body"]):
        record(conn, "issue", issue_id, "edited", f"revision {_revise(conn, issue_id, after['title'], after['body'])}")
    if after["parent_id"] != issue["parent_id"]:
        record(conn, "issue", issue_id, "parent_changed",
               f"{_or_none(issue['parent_id'])} → {_or_none(after['parent_id'])}")
    if after["project_ids"] != issue["project_ids"]:
        record(conn, "issue", issue_id, "projects_changed",
               f"{', '.join(issue['project_ids'])} → {', '.join(after['project_ids'])}")
    return after


def _or_none(parent_id: int | None) -> str:
    return "none" if parent_id is None else str(parent_id)


def close_issue(conn: sqlite3.Connection, issue_id: int, body: IssueClose) -> dict:
    if get_issue(conn, issue_id)["state"] == "closed":
        raise ApiError(409, "WRONG_STATE", f"issue {issue_id} is already closed")
    active = conn.execute("SELECT id, state FROM jobs WHERE issue_id = ? AND state IN ('queued', 'running', 'checking')"
                          " ORDER BY id", (issue_id,)).fetchone()
    if active is not None:
        raise ApiError(409, "ISSUE_HAS_ACTIVE_JOB", f"job {active['id']} of issue {issue_id} is {active['state']}")
    child = conn.execute("SELECT id FROM issues WHERE parent_id = ? AND state = 'open' ORDER BY id",
                         (issue_id,)).fetchone()
    if child is not None:
        raise ApiError(409, "ISSUE_HAS_OPEN_CHILD", f"child issue {child['id']} of issue {issue_id} is open")
    ts = now()
    conn.execute("UPDATE issues SET state = 'closed', close_reason = ?, closed_at = ?, updated_at = ? WHERE id = ?",
                 (body.reason, ts, ts, issue_id))
    record(conn, "issue", issue_id, "closed", body.reason)
    return get_issue(conn, issue_id)


def reopen_issue(conn: sqlite3.Connection, issue_id: int) -> dict:
    issue = get_issue(conn, issue_id)
    if issue["state"] == "open":
        raise ApiError(409, "WRONG_STATE", f"issue {issue_id} is open")
    if issue["parent_id"] is not None and get_issue(conn, issue["parent_id"])["state"] == "closed":
        raise ApiError(409, "ISSUE_PARENT_CLOSED", f"issue {issue_id} is under issue {issue['parent_id']}, which is closed")
    conn.execute("UPDATE issues SET state = 'open', close_reason = NULL, closed_at = NULL, updated_at = ? WHERE id = ?",
                 (now(), issue_id))
    record(conn, "issue", issue_id, "reopened")
    return get_issue(conn, issue_id)

