import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

# Schema version 2 (docs/design/workflow-model.md 3). A task-board DB (version 1
# or older) is refused at startup (`Database`).
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,  -- immutable short code
    name        TEXT NOT NULL,
    context     TEXT NOT NULL DEFAULT '',
    conventions TEXT NOT NULL DEFAULT '[]',  -- JSON array
    goal        TEXT NOT NULL DEFAULT '',
    strategy    TEXT NOT NULL DEFAULT '',
    feedback    TEXT NOT NULL DEFAULT '',
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_repos (
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    path           TEXT NOT NULL,
    default_branch TEXT,
    setup          TEXT NOT NULL DEFAULT '[]',  -- JSON array of commands
    test_command   TEXT NOT NULL DEFAULT '',
    position       INTEGER NOT NULL,
    PRIMARY KEY (project_id, name)
);

CREATE TABLE IF NOT EXISTS workflows (
    id                  TEXT PRIMARY KEY,           -- <KEY>-W<n>
    num                 INTEGER NOT NULL UNIQUE,    -- creation order
    project_id          TEXT NOT NULL REFERENCES projects(id),
    title               TEXT NOT NULL,
    goal                TEXT NOT NULL DEFAULT '',
    intent              TEXT NOT NULL DEFAULT '',   -- the human's words, verbatim
    interpretation      TEXT NOT NULL DEFAULT '',
    state               TEXT NOT NULL,
    small               INTEGER NOT NULL DEFAULT 0,
    legacy              INTEGER NOT NULL DEFAULT 0,
    held_from           TEXT,
    hold_reason         TEXT,
    abandon_reason      TEXT,
    lead_session_id     TEXT,           -- the lead's app session (the top session messages it)
    lead_hook_session_id TEXT,          -- the Claude Code session id its hooks send; the first heartbeat binds it
    lead_heartbeat_at   TEXT,
    lead_risks          TEXT NOT NULL DEFAULT '[]',
    version             INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    started_at          TEXT,
    verify_requested_at TEXT,
    done_at             TEXT
);
CREATE INDEX IF NOT EXISTS idx_workflows_project ON workflows(project_id, state);

CREATE TABLE IF NOT EXISTS workflow_depends (
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    depends_on  TEXT NOT NULL REFERENCES workflows(id),
    PRIMARY KEY (workflow_id, depends_on)
);

CREATE TABLE IF NOT EXISTS workflow_repos (
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    repo        TEXT NOT NULL,  -- project_repos.name of the workflow's project
    branch      TEXT,
    base        TEXT,
    worktree    TEXT,           -- the lead's worktree, recorded when its home folder is prepared
    merged_commit TEXT,         -- base tip after the final merge (workflow done)
    merged_at   TEXT,
    PRIMARY KEY (workflow_id, repo)
);

CREATE TABLE IF NOT EXISTS criteria (
    workflow_id    TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    num            INTEGER NOT NULL,
    text           TEXT NOT NULL,
    state          TEXT NOT NULL,  -- unmet | in_review | met | removed
    evidence       TEXT NOT NULL DEFAULT '',
    review_notes   TEXT NOT NULL DEFAULT '',
    rejected_count INTEGER NOT NULL DEFAULT 0,
    reviewed_by    TEXT,  -- agent id of the reviewer subagent behind the last verdict
    version        INTEGER NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (workflow_id, num)
);

CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,           -- <KEY>-<n>
    num           INTEGER NOT NULL UNIQUE,    -- creation order across the board
    project_id    TEXT NOT NULL,
    workflow_id   TEXT NOT NULL REFERENCES workflows(id),
    position      REAL NOT NULL,              -- order inside the workflow = execution order
    title         TEXT NOT NULL,
    constraints   TEXT NOT NULL DEFAULT '[]',
    inputs        TEXT NOT NULL DEFAULT '[]',
    criteria      TEXT NOT NULL DEFAULT '[]', -- JSON array of criterion numbers
    state         TEXT NOT NULL,              -- waiting | in_progress | done | blocked | cancelled
    planned       INTEGER NOT NULL,
    edited        INTEGER NOT NULL DEFAULT 0,
    blocked_reason TEXT,
    request_id    INTEGER,
    note          TEXT NOT NULL DEFAULT '',
    concern       INTEGER NOT NULL DEFAULT 0,
    artifacts     TEXT NOT NULL DEFAULT '[]',
    change_reason TEXT,
    legacy        TEXT,                       -- JSON of the task board fields (migrated tasks)
    version       INTEGER NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    started_at    TEXT,
    done_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_workflow ON tasks(workflow_id, position);

CREATE TABLE IF NOT EXISTS requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id TEXT NOT NULL REFERENCES workflows(id),
    task_id     TEXT,
    kind        TEXT NOT NULL,  -- question | repo | criteria_change | verification
    blocking    INTEGER NOT NULL,
    state       TEXT NOT NULL,  -- open | approved | rejected | answered | withdrawn
    payload     TEXT NOT NULL DEFAULT '{}',
    answer      TEXT,
    verbatim    TEXT,
    created_by  TEXT,
    resolved_by TEXT,
    created_at  TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_open ON requests(state, workflow_id);

-- Activity history. No FKs so history survives deletions.
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT,
    workflow_id TEXT,
    subject     TEXT NOT NULL,  -- project | workflow | criterion | task | request | session | tool
    subject_id  TEXT,
    type        TEXT NOT NULL,
    actor       TEXT,
    token       TEXT,           -- authenticated token name; NULL for system work or MAO_AUTH=off
    version     INTEGER,
    changes     TEXT NOT NULL DEFAULT '{}',
    meta        TEXT,
    at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_workflow ON events(workflow_id, id);
CREATE INDEX IF NOT EXISTS idx_events_subject ON events(subject, subject_id, id);

-- Old task ID -> current ID (case-insensitive lookups use the upper-case form).
CREATE TABLE IF NOT EXISTS task_aliases (
    old_id TEXT PRIMARY KEY,
    new_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_aliases_new ON task_aliases(new_id);

-- Monotonic id counters so deleted ids are never reused.
CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

-- API tokens (board/auth). Only the SHA-256 hex of the token is stored.
CREATE TABLE IF NOT EXISTS api_tokens (
    id           TEXT PRIMARY KEY,  -- tok_ + 8 hex
    name         TEXT NOT NULL UNIQUE,
    scope        TEXT NOT NULL CHECK (scope IN ('read', 'write', 'admin')),
    kind         TEXT NOT NULL DEFAULT 'agent' CHECK (kind IN ('human', 'agent')),
    hash         TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
"""

SCHEMA_VERSION = 2


def is_v1(conn: sqlite3.Connection) -> bool:
    """True for a task-board DB (schema version 1 or older): `tasks` has `goal`."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    return "goal" in cols


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for name in ("task", "workflow"):
        conn.execute("INSERT OR IGNORE INTO counters (name, value) VALUES (?, 0)", (name,))


class Database:
    """Embedded SQLite file. One connection per transaction.

    A new DB gets the current schema and version here. An old task-board DB raises
    RuntimeError before anything is written to it.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if is_v1(conn):  # check first: switching to WAL already writes to the file
                raise RuntimeError(
                    f"{self.path} is a task-board DB (user_version {version}) and this server no longer "
                    "upgrades it; it was left unchanged. Upgrade it with an earlier server release first."
                )
            conn.execute("PRAGMA journal_mode = WAL")
            create_schema(conn)
            if version == 0:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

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
        # sequences (version checks, state transitions) are atomic.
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
