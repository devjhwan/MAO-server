import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id                  TEXT PRIMARY KEY,
    num                 INTEGER NOT NULL UNIQUE,
    status              TEXT NOT NULL,
    priority            TEXT NOT NULL DEFAULT 'MEDIUM',
    assignee            TEXT,
    goal                TEXT NOT NULL,
    context             TEXT NOT NULL,
    input_files         TEXT NOT NULL,  -- JSON array
    constraints         TEXT NOT NULL,  -- JSON array
    acceptance_criteria TEXT NOT NULL,  -- JSON array
    artifacts           TEXT NOT NULL DEFAULT '[]',  -- JSON array of result locations
    reviewer            TEXT,
    review_notes        TEXT NOT NULL DEFAULT '',
    review_rejected_count INTEGER NOT NULL DEFAULT 0,
    project_id          TEXT,
    lease_id            TEXT,
    lease_expires_at    TEXT,
    lease_expired_count INTEGER NOT NULL DEFAULT 0,
    version             INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_depends (
    task_id    TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on TEXT NOT NULL REFERENCES tasks(id),
    position   INTEGER NOT NULL,
    PRIMARY KEY (task_id, depends_on)
);
CREATE INDEX IF NOT EXISTS idx_task_depends_on ON task_depends(depends_on);
CREATE INDEX IF NOT EXISTS idx_tasks_lease ON tasks(status, lease_expires_at);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, status);

-- Change history. No FK to tasks so history survives deletion.
CREATE TABLE IF NOT EXISTS task_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    type    TEXT NOT NULL,
    actor   TEXT,
    version INTEGER NOT NULL,
    changes TEXT NOT NULL,  -- JSON {field: [old, new]}
    meta    TEXT,           -- JSON, e.g. {"pending": [...], "trigger": "MS-1"}
    at      TEXT NOT NULL,
    token   TEXT            -- authenticated token name (deploy.md 5.7); NULL for system work or MAO_AUTH=off
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id, id);

CREATE TABLE IF NOT EXISTS projects (
    id             TEXT PRIMARY KEY,
    key            TEXT,  -- immutable short code, unique (index added in Database.__init__)
    name           TEXT NOT NULL,
    repo_path      TEXT NOT NULL,
    default_branch TEXT,
    context        TEXT NOT NULL DEFAULT '',
    setup          TEXT NOT NULL DEFAULT '[]',  -- JSON array of commands
    test_command   TEXT NOT NULL DEFAULT '',
    conventions    TEXT NOT NULL DEFAULT '[]',  -- JSON array
    version        INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

-- Old task ID -> current ID (case-insensitive lookups use the upper-case form).
-- No FK to tasks so history of a deleted task stays reachable through its old ID.
CREATE TABLE IF NOT EXISTS task_aliases (
    old_id TEXT PRIMARY KEY,
    new_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_aliases_new ON task_aliases(new_id);

-- Left over from the removed dispatcher switch.
DROP TABLE IF EXISTS dispatcher;

-- Task statuses and allowed manual transitions (board/statuses). tasks.status has
-- no FK to statuses; the service keeps it consistent (startup check, delete checks).
CREATE TABLE IF NOT EXISTS statuses (
    id          TEXT PRIMARY KEY,           -- tasks.status value
    kind        TEXT NOT NULL,              -- board.statuses.models.Kind
    label       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    position    INTEGER NOT NULL,           -- board column order (then id)
    is_default  INTEGER NOT NULL DEFAULT 0, -- 0/1: target of automatic moves into the kind
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transitions (
    id          TEXT PRIMARY KEY,           -- name, e.g. "approve"
    from_status TEXT NOT NULL REFERENCES statuses(id) ON DELETE CASCADE,
    to_status   TEXT NOT NULL REFERENCES statuses(id) ON DELETE CASCADE,
    rules       TEXT NOT NULL DEFAULT '[]', -- JSON array of rule names
    description TEXT NOT NULL DEFAULT '',
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (from_status, to_status)
);

-- Monotonic id counter so deleted ids are never reused.
CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

-- API tokens (board/auth, docs/design/deploy.md 5.3). Only the SHA-256 hex of the
-- token is stored. Names stay taken after revoke.
CREATE TABLE IF NOT EXISTS api_tokens (
    id           TEXT PRIMARY KEY,  -- tok_ + 8 hex
    name         TEXT NOT NULL UNIQUE,
    scope        TEXT NOT NULL CHECK (scope IN ('read', 'write', 'admin')),
    hash         TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
"""


def _add_project_key(conn: sqlite3.Connection) -> None:
    """Older DBs lack projects.key: add the column, then its unique index (the index
    can't live in SCHEMA because the script would fail on such a DB)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)")}
    if "key" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN key TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_key ON projects(key)")


def _add_event_token(conn: sqlite3.Connection) -> None:
    """Older DBs lack task_events.token (docs/design/deploy.md 5.7): add it; old rows stay NULL."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_events)")}
    if "token" not in cols:
        conn.execute("ALTER TABLE task_events ADD COLUMN token TEXT")


class Database:
    """Embedded SQLite file. One connection per transaction."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR IGNORE INTO counters (name, value) VALUES ('task', 0)")
            _add_project_key(conn)
            _add_event_token(conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path, isolation_level=None, timeout=10, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        # BEGIN IMMEDIATE takes the write lock up front, so read-check-write
        # sequences (version checks, status transitions) are atomic.
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
