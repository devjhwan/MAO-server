"""Startup data migrations, numbered by `PRAGMA user_version`.

- 1 -> 2: task board -> workflow model (docs/design/workflow-model.md 11). The old
  tables stay, renamed with a `v1_` prefix; every project with tasks gets a done
  legacy workflow `<KEY>-W1` holding them.

A task-board DB older than version 1 (legacy `TK-` ids) must first be opened by the
previous server release. The upgrade runs in one write transaction, so a failure
rolls everything back and startup fails with the DB as it was.
"""

import json
import logging
import re
import sqlite3

from board.core.clock import now
from board.core.db import SCHEMA, SCHEMA_VERSION, Database, is_v1
from board.core.helpers import dumps

log = logging.getLogger("mao")

# Raw SQL on purpose: core imports no domain package.
V1_TABLES = ("tasks", "task_depends", "task_events", "projects", "statuses", "transitions")
LEGACY_TITLE = "Legacy tasks"
LEGACY_GOAL = "Tasks from the task board before workflows existed."


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _statements(script: str) -> list[str]:
    """SCHEMA split into statements (executescript would commit the transaction)."""
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):  # comments may contain ';'
            out.append(buf.strip())
            buf = ""
    return [s for s in out if s]


def repo_name(path: str) -> str:
    """Slug of a repository path's last folder (project_repos.name)."""
    last = re.split(r"[\\/]", path.rstrip("\\/"))[-1].lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", last).strip("-._")
    return (slug or "repo")[:64]


def _next(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute(
        "INSERT INTO counters (name, value) VALUES (?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value",
        (name,),
    ).fetchone()[0]


def _done_statuses(conn: sqlite3.Connection, tables: set[str]) -> set[str]:
    if "v1_statuses" in tables:
        return {r[0] for r in conn.execute("SELECT id FROM v1_statuses WHERE kind = 'done'")}
    return {"DONE"}


def _upgrade_1_to_2(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA defer_foreign_keys = ON")
    present = _tables(conn)
    for t in V1_TABLES:
        if t in present:
            conn.execute(f"ALTER TABLE {t} RENAME TO v1_{t}")
    for stmt in _statements(SCHEMA):
        conn.execute(stmt)
    for name in ("task", "workflow"):
        conn.execute("INSERT OR IGNORE INTO counters (name, value) VALUES (?, 0)", (name,))
    if "kind" not in _columns(conn, "api_tokens"):
        conn.execute("ALTER TABLE api_tokens ADD COLUMN kind TEXT NOT NULL DEFAULT 'agent'")

    ts = now()
    tables = _tables(conn)
    projects = conn.execute("SELECT * FROM v1_projects ORDER BY id").fetchall()
    keys = {}
    for p in projects:
        keys[p["id"]] = p["key"]
        conn.execute(
            "INSERT INTO projects (id, key, name, context, conventions, version, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (p["id"], p["key"], p["name"], p["context"], p["conventions"], p["version"], p["created_at"], ts),
        )
        if p["repo_path"]:
            conn.execute(
                "INSERT INTO project_repos (project_id, name, path, default_branch, setup, test_command, position)"
                " VALUES (?, ?, ?, ?, ?, ?, 0)",
                (p["id"], repo_name(p["repo_path"]), p["repo_path"], p["default_branch"], p["setup"], p["test_command"]),
            )

    done = _done_statuses(conn, tables)
    depends: dict[str, list[str]] = {}
    for r in conn.execute("SELECT task_id, depends_on FROM v1_task_depends ORDER BY position"):
        depends.setdefault(r["task_id"], []).append(r["depends_on"])
    workflow_of: dict[str, str] = {}
    tasks = conn.execute("SELECT * FROM v1_tasks ORDER BY num").fetchall()
    for t in tasks:
        project_id = t["project_id"] or "inbox"
        if project_id not in workflow_of:
            wf = f"{keys[project_id]}-W{_next(conn, 'wf:' + keys[project_id])}"
            num = _next(conn, "workflow")
            conn.execute(
                "INSERT INTO workflows (id, num, project_id, title, goal, state, small, legacy, version,"
                " created_at, updated_at, done_at) VALUES (?, ?, ?, ?, ?, 'done', 0, 1, 1, ?, ?, ?)",
                (wf, num, project_id, LEGACY_TITLE, LEGACY_GOAL, ts, ts, ts),
            )
            workflow_of[project_id] = wf
        is_done = t["status"] in done
        legacy = {
            "status": t["status"], "priority": t["priority"], "assignee": t["assignee"],
            "reviewer": t["reviewer"], "context": t["context"],
            "acceptance_criteria": json.loads(t["acceptance_criteria"]),
            "review_notes": t["review_notes"], "review_rejected_count": t["review_rejected_count"],
            "depends": depends.get(t["id"], []),
        }
        conn.execute(
            "INSERT INTO tasks (id, num, project_id, workflow_id, position, title, constraints, inputs, state,"
            " planned, change_reason, artifacts, legacy, version, created_at, updated_at, done_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
            (
                t["id"], t["num"], project_id, workflow_of[project_id], float(t["num"]), t["goal"],
                t["constraints"], t["input_files"], "done" if is_done else "cancelled",
                None if is_done else f"legacy: was {t['status']}", t["artifacts"], dumps(legacy),
                t["version"], t["created_at"], t["updated_at"], t["updated_at"] if is_done else None,
            ),
        )

    token = "e.token" if "token" in _columns(conn, "v1_task_events") else "NULL"  # pre-auth DBs lack it
    conn.execute(
        "INSERT INTO events (id, project_id, workflow_id, subject, subject_id, type, actor, token, version,"
        " changes, meta, at) SELECT e.id, t.project_id, t.workflow_id, 'task', e.task_id, e.type, e.actor,"
        f" {token}, e.version, e.changes, e.meta, e.at FROM v1_task_events e LEFT JOIN tasks t ON t.id = e.task_id"
    )
    for project_id, wf in workflow_of.items():
        conn.execute(
            "INSERT INTO events (project_id, workflow_id, subject, subject_id, type, actor, version, changes, meta, at)"
            " VALUES (?, ?, 'workflow', ?, 'migrated', 'system', 1, '{}', ?, ?)",
            (project_id, wf, wf, dumps({"tasks": sum(1 for t in tasks if (t["project_id"] or "inbox") == project_id)}), ts),
        )
    log.info("workflow migration: %d projects, %d tasks into %d legacy workflows", len(projects), len(tasks), len(workflow_of))


def migrate(db: Database) -> None:
    """Bring the DB to SCHEMA_VERSION. A new DB already has it (Database)."""
    with db.transaction(write=True) as conn:
        if not is_v1(conn):
            return
        version = _user_version(conn)
        if version < 1:
            raise RuntimeError(
                "this task-board DB predates task ids <KEY>-<n> (user_version 0): "
                "start the previous server release once to migrate it, then this one"
            )
        _upgrade_1_to_2(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
