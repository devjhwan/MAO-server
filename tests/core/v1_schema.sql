-- Task-board schema (user_version 1), copied from the last release before workflows.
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
