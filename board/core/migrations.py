"""Startup data migrations, numbered by `PRAGMA user_version`.

- 0 -> 1: rename every legacy `TK-<nnnn>` task to `<KEY>-<n>` of its project
  (project-less ones move to `inbox`), keeping `num`. See docs/design/task-ids.md 5.8.

Each step runs in one write transaction, so a failure rolls everything back and
startup fails with the DB as it was. The version is re-read inside the
transaction, so two servers starting together migrate only once.
"""

import logging
import sqlite3

from board.core.clock import now
from board.core.db import Database
from board.projects.inbox import INBOX_ID
from board.tasks.events import record
from board.tasks.ids import next_key_id

log = logging.getLogger("mao")

SCHEMA_VERSION = 1


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _rename_legacy_tasks(conn: sqlite3.Connection) -> None:
    # task_depends FKs are checked at COMMIT (foreign_keys can't be turned off inside a transaction).
    conn.execute("PRAGMA defer_foreign_keys = ON")
    leased = [r["id"] for r in conn.execute("SELECT id FROM tasks WHERE lease_id IS NOT NULL ORDER BY num")]
    if leased:
        log.warning(
            "task id migration: tasks with an active lease: %s (upgrade while idle; their sessions keep the old ids)",
            ", ".join(leased),
        )
    keys = {r["id"]: r["key"] for r in conn.execute("SELECT id, key FROM projects")}
    targets = conn.execute(
        "SELECT id, project_id FROM tasks WHERE id GLOB 'TK-[0-9][0-9][0-9][0-9]*' ORDER BY num"
    ).fetchall()
    ts = now()
    for row in targets:
        old, project_id = row["id"], row["project_id"]
        target = project_id if project_id is not None else INBOX_ID
        new = next_key_id(conn, keys[target])
        conn.execute(
            "UPDATE tasks SET id = ?, project_id = ?, version = version + 1, updated_at = ? WHERE id = ?",
            (new, target, ts, old),
        )
        conn.execute("UPDATE task_depends SET task_id = ? WHERE task_id = ?", (new, old))
        conn.execute("UPDATE task_depends SET depends_on = ? WHERE depends_on = ?", (new, old))
        conn.execute("UPDATE task_events SET task_id = ? WHERE task_id = ?", (new, old))
        conn.execute("INSERT INTO task_aliases (old_id, new_id) VALUES (?, ?)", (old, new))
        version = conn.execute("SELECT version FROM tasks WHERE id = ?", (new,)).fetchone()[0]
        changes: dict[str, list] = {"id": [old, new]}
        if project_id != target:
            changes["project_id"] = [project_id, target]
        record(conn, new, "id_changed", "system", version, changes)
    left = conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id IS NULL").fetchone()[0]
    if left:
        raise RuntimeError(f"task id migration left {left} tasks without a project")
    if targets:
        log.info("task id migration: renamed %d TK- tasks", len(targets))


def migrate(db: Database) -> None:
    """Bring the DB to SCHEMA_VERSION. A new DB only gets its version set."""
    with db.transaction(write=True) as conn:
        if _user_version(conn) >= 1:
            return
        _rename_legacy_tasks(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
