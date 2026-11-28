"""Reserved read-only project `inbox` (key INBOX) for tasks that fit no project."""

import sqlite3

from board.core.clock import now
from board.core.errors import ApiError

INBOX_ID = "inbox"
INBOX_KEY = "INBOX"
INBOX_CONTEXT = (
    "Catch-all for tasks that fit no project. Discouraged: register a project and create "
    "tasks there instead. Has no repository; start_work does not take inbox tasks."
)


def ensure_inbox(conn: sqlite3.Connection) -> None:
    """Create `inbox` if missing. Raises RuntimeError if its id or key is taken by another project."""
    row = conn.execute("SELECT key, repo_path FROM projects WHERE id = ?", (INBOX_ID,)).fetchone()
    if row is not None:
        if row["key"] == INBOX_KEY and row["repo_path"] == "":
            return
        raise RuntimeError(
            f"project id {INBOX_ID} is reserved; rename or delete the existing project {INBOX_ID} "
            f"(key {row['key']}, repo_path {row['repo_path']!r}) before starting this server"
        )
    other = conn.execute("SELECT id FROM projects WHERE key = ?", (INBOX_KEY,)).fetchone()
    if other is not None:
        raise RuntimeError(f"project key {INBOX_KEY} is reserved for {INBOX_ID} but used by project {other['id']}")
    ts = now()
    conn.execute(
        "INSERT INTO projects (id, key, name, repo_path, default_branch, context, setup, test_command,"
        " conventions, version, created_at, updated_at) VALUES (?, ?, 'Inbox', '', NULL, ?, '[]', '', '[]', 1, ?, ?)",
        (INBOX_ID, INBOX_KEY, INBOX_CONTEXT, ts, ts),
    )


def check_not_reserved(project_id: str) -> None:
    if project_id == INBOX_ID:
        raise ApiError(409, "PROJECT_RESERVED", f"project {INBOX_ID} is reserved")
