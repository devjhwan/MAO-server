import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    repo           TEXT NOT NULL UNIQUE COLLATE NOCASE,  -- owner/name on GitHub
    routine_id     TEXT NOT NULL,
    staging_branch TEXT NOT NULL,
    main_branch    TEXT NOT NULL,
    checks         TEXT NOT NULL,         -- JSON array of required GitHub Actions job names
    created_at     TEXT NOT NULL,
    qa             INTEGER NOT NULL DEFAULT 1,  -- 0: jobs merge without QA once the checks pass
    description    TEXT NOT NULL DEFAULT ''     -- plain text; line breaks allowed
);

-- A piece of work still to do; jobs hand it to sessions.
CREATE TABLE IF NOT EXISTS issues (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_ids  TEXT NOT NULL,           -- JSON array of project ids, at least one
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    state        TEXT NOT NULL CHECK (state IN ('open', 'closed')),
    close_reason TEXT CHECK (close_reason IN ('done', 'dropped')),  -- NULL while open
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    closed_at    TEXT,
    parent_id    INTEGER REFERENCES issues(id)  -- NULL: a top-level issue
);
CREATE INDEX IF NOT EXISTS idx_issues_parent ON issues(parent_id);

CREATE TABLE IF NOT EXISTS jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    title      TEXT NOT NULL,
    request    TEXT NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',  -- plain text for people; never sent to sessions
    criteria   TEXT NOT NULL,             -- JSON array
    depends    TEXT NOT NULL,             -- JSON array of job ids
    state      TEXT NOT NULL CHECK (state IN
        ('queued', 'running', 'checking', 'staged', 'released', 'failed', 'cancelled')),
    detail     TEXT NOT NULL DEFAULT '',  -- why it is where it is
    stage      TEXT NOT NULL DEFAULT 'implement' CHECK (stage IN
        ('implement', 'ci', 'qa', 'merge', 'release', 'done')),  -- the step it is at, or where it stopped
    release_pr INTEGER,
    light      INTEGER NOT NULL DEFAULT 0,  -- 1: merged without a QA session first
    revises    INTEGER REFERENCES jobs(id),  -- the staged job this one changes
    issue_id   INTEGER REFERENCES issues(id),
    start_refused_at TEXT,                -- queued after refused starts: the first refusal
    start_retry_at   TEXT,                -- and when to try again
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- At most one active job per project (= repository).
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active ON jobs(project_id) WHERE state IN ('running', 'checking');
CREATE INDEX IF NOT EXISTS idx_jobs_issue ON jobs(issue_id);

-- One cloud session: 'implement' works on a branch of its own, 'qa' checks the result
-- ('break' in runs from before the QA session was named so).
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES jobs(id),
    branch      TEXT NOT NULL DEFAULT '',
    session_url TEXT,
    pr          INTEGER,
    head_sha    TEXT,
    summary     TEXT NOT NULL DEFAULT '',  -- implement: the PR body; qa: its DONE comment; break: the verdict
    started_at  TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'implement',
    key         TEXT,                      -- qa, break: proves that a comment comes from this session
    -- What the session used, read from its log after it ended
    input_tokens       INTEGER,
    output_tokens      INTEGER,
    cache_write_tokens INTEGER,
    cache_read_tokens  INTEGER,
    cost_usd           REAL                -- list price; for comparison only
);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id);

-- One run of qa.yml in the QA repository: the tests of a QA session, run against one commit of the job.
CREATE TABLE IF NOT EXISTS qa_checks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     INTEGER NOT NULL REFERENCES runs(id),  -- the QA session
    sha        TEXT NOT NULL,             -- the commit of the project tested
    ref        TEXT NOT NULL,             -- of the QA repository
    started_at TEXT NOT NULL,
    dispatched_at TEXT,                   -- when qa.yml was started; NULL until the engine starts it
    url        TEXT,                      -- of the workflow run, once found
    passed     INTEGER,                   -- NULL until the result is read
    result     TEXT,                      -- qa-result.json
    error      TEXT,                      -- why a person is needed
    -- A person's judgement of the tests that failed: 'wrong' (a QA session fixes them) or 'right' (the code is fixed)
    judgement          TEXT CHECK (judgement IN ('wrong', 'right')),
    judgement_reason   TEXT,
    judgement_acted_at TEXT               -- when the server acted on it; NULL until then
);
CREATE INDEX IF NOT EXISTS idx_qa_checks_run ON qa_checks(run_id);

-- What happened to every project, job and issue. item_id is the item's id as text; the code that writes a row checks
-- that the item exists. actor: the token name, or 'system' for the server itself.
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL CHECK (item_type IN ('project', 'job', 'issue')),
    item_id   TEXT NOT NULL,
    action    TEXT NOT NULL,
    detail    TEXT NOT NULL DEFAULT '',
    actor     TEXT NOT NULL,
    at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_item ON events(item_type, item_id, id);

-- The whole title and body of an issue after each change, the first one included.
CREATE TABLE IF NOT EXISTS issue_revisions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id INTEGER NOT NULL REFERENCES issues(id),
    title    TEXT NOT NULL,
    body     TEXT NOT NULL,
    actor    TEXT NOT NULL,
    at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_issue_revisions_issue ON issue_revisions(issue_id, id);

-- Measurement. A grade: hidden tests run on one commit of a job.
CREATE TABLE IF NOT EXISTS grades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER NOT NULL REFERENCES jobs(id),
    code         TEXT NOT NULL CHECK (code IN ('before', 'final', 'single')),
    commit_sha   TEXT NOT NULL,
    tests_commit TEXT NOT NULL,            -- of the hidden tests
    passed       INTEGER NOT NULL,
    failed       INTEGER NOT NULL,
    invalid      INTEGER NOT NULL,         -- hidden tests left out, with the reason in a note
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL             -- token name, or 'system'
);
CREATE INDEX IF NOT EXISTS idx_grades_job ON grades(job_id, id);

-- What a person or the measuring Claude found out about a job.
CREATE TABLE IF NOT EXISTS notes (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    run_id INTEGER REFERENCES runs(id),
    kind   TEXT NOT NULL,
    label  TEXT NOT NULL,
    text   TEXT NOT NULL,
    at     TEXT NOT NULL,
    actor  TEXT NOT NULL,      -- token name, or 'system'
    test   TEXT                -- verdict on a qa run: the failed test of its first qa.yml check it classifies
);
CREATE INDEX IF NOT EXISTS idx_notes_job ON notes(job_id, id);

-- Only the SHA-256 hex of a token is stored.
CREATE TABLE IF NOT EXISTS tokens (
    id           TEXT PRIMARY KEY,  -- tok_ + 8 hex
    name         TEXT NOT NULL UNIQUE,
    scope        TEXT NOT NULL CHECK (scope IN ('read', 'write', 'admin')),
    hash         TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
"""

# The stage of a job stored before stages were, from its state and, for checking, failed and cancelled jobs: queued
# again after it last started (its events), or no pull request in its latest implement run: implement; a person needed
# to merge: merge; a QA session after that run (a qa.yml check that passed on the run's head: merge; else qa; never for
# jobs without QA); otherwise ci.
_LAST_EVENT = "(SELECT MAX(id) FROM events WHERE job_id = jobs.id AND type = '{}')"
_LAST_RUN = "(SELECT MAX(id) FROM runs WHERE job_id = jobs.id AND kind = 'implement')"
STAGE_OF_STORED_JOBS = f"""
UPDATE jobs SET stage = CASE
    WHEN state IN ('queued', 'running') THEN 'implement'
    WHEN state = 'staged' THEN 'release'
    WHEN state = 'released' THEN 'done'
    WHEN {_LAST_EVENT.format('queued')} > COALESCE({_LAST_EVENT.format('running')}, 0)
        OR (SELECT pr FROM runs WHERE id = {_LAST_RUN}) IS NULL THEN 'implement'
    WHEN state = 'checking' AND detail LIKE 'needs a person to merge%' THEN 'merge'
    WHEN light OR NOT (SELECT qa FROM projects WHERE id = jobs.project_id)
        OR NOT EXISTS (SELECT 1 FROM runs WHERE job_id = jobs.id AND kind IN ('qa', 'break') AND id > {_LAST_RUN})
        THEN 'ci'
    WHEN EXISTS (SELECT 1 FROM qa_checks c JOIN runs q ON q.id = c.run_id JOIN runs r ON r.id = {_LAST_RUN}
                 WHERE q.job_id = jobs.id AND q.id > r.id AND c.sha = r.head_sha AND c.passed = 1) THEN 'merge'
    ELSE 'qa'
END;
"""

SCHEMA_VERSION = 17
MIGRATIONS = {  # from version -> statements to the next version
    3: """
ALTER TABLE jobs ADD COLUMN light INTEGER NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'implement';
ALTER TABLE runs ADD COLUMN key TEXT;
""",
    4: """
ALTER TABLE jobs ADD COLUMN revises INTEGER REFERENCES jobs(id);
""",
    5: """
ALTER TABLE runs ADD COLUMN input_tokens INTEGER;
ALTER TABLE runs ADD COLUMN output_tokens INTEGER;
ALTER TABLE runs ADD COLUMN cache_write_tokens INTEGER;
ALTER TABLE runs ADD COLUMN cache_read_tokens INTEGER;
ALTER TABLE runs ADD COLUMN cost_usd REAL;
""",
    6: """
ALTER TABLE jobs ADD COLUMN issue_id INTEGER REFERENCES issues(id);
""",
    7: """
ALTER TABLE projects ADD COLUMN qa INTEGER NOT NULL DEFAULT 1;
""",
    8: """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id),
    run_id INTEGER REFERENCES runs(id), kind TEXT NOT NULL, label TEXT NOT NULL, text TEXT NOT NULL,
    at TEXT NOT NULL, actor TEXT
);
ALTER TABLE notes ADD COLUMN test TEXT;
""",
    9: """
CREATE TABLE IF NOT EXISTS qa_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES runs(id), sha TEXT NOT NULL,
    ref TEXT NOT NULL, started_at TEXT NOT NULL, url TEXT, passed INTEGER, result TEXT, error TEXT
);
ALTER TABLE qa_checks ADD COLUMN dispatched_at TEXT;
UPDATE qa_checks SET dispatched_at = started_at;
""",
    10: """
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_ids TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'closed')), close_reason TEXT CHECK (close_reason IN ('done', 'dropped')),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT
);
ALTER TABLE issues ADD COLUMN parent_id INTEGER REFERENCES issues(id);
""",
    11: """
ALTER TABLE jobs ADD COLUMN start_refused_at TEXT;
ALTER TABLE jobs ADD COLUMN start_retry_at TEXT;
""",
    12: """
ALTER TABLE projects ADD COLUMN description TEXT NOT NULL DEFAULT '';
""",
    13: f"""
ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT 'implement' CHECK (stage IN
    ('implement', 'ci', 'qa', 'merge', 'release', 'done'));
{STAGE_OF_STORED_JOBS}
""",
    14: """
ALTER TABLE jobs ADD COLUMN summary TEXT NOT NULL DEFAULT '';
""",
    # One log for projects, jobs and issues, keeping ids, order, detail and at; 'system' instead of NULL actors; one revision of every issue.
    15: """
CREATE TABLE IF NOT EXISTS grades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id),
    code TEXT NOT NULL CHECK (code IN ('before', 'final', 'single')), commit_sha TEXT NOT NULL,
    tests_commit TEXT NOT NULL, passed INTEGER NOT NULL, failed INTEGER NOT NULL, invalid INTEGER NOT NULL,
    at TEXT NOT NULL, actor TEXT
);
CREATE TABLE events_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL CHECK (item_type IN ('project', 'job', 'issue')), item_id TEXT NOT NULL,
    action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL, at TEXT NOT NULL
);
INSERT INTO events_new (id, item_type, item_id, action, detail, actor, at)
    SELECT id, CASE WHEN job_id IS NULL THEN 'project' ELSE 'job' END, COALESCE(job_id, project_id),
           CASE WHEN job_id IS NOT NULL THEN type WHEN type = 'project_created' THEN 'created'
                WHEN type = 'project_updated' THEN 'updated' ELSE type END,
           detail, COALESCE(actor, 'system'), at
    FROM events ORDER BY id;
DELETE FROM sqlite_sequence WHERE name = 'events_new';
UPDATE sqlite_sequence SET name = 'events_new' WHERE name = 'events';  -- ids are never used again
DROP TABLE events;
ALTER TABLE events_new RENAME TO events;
CREATE TABLE grades_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id),
    code TEXT NOT NULL CHECK (code IN ('before', 'final', 'single')), commit_sha TEXT NOT NULL,
    tests_commit TEXT NOT NULL, passed INTEGER NOT NULL, failed INTEGER NOT NULL, invalid INTEGER NOT NULL,
    at TEXT NOT NULL, actor TEXT NOT NULL
);
INSERT INTO grades_new SELECT id, job_id, code, commit_sha, tests_commit, passed, failed, invalid, at,
                              COALESCE(actor, 'system') FROM grades ORDER BY id;
DELETE FROM sqlite_sequence WHERE name = 'grades_new';
UPDATE sqlite_sequence SET name = 'grades_new' WHERE name = 'grades';  -- ids are never used again
DROP TABLE grades;
ALTER TABLE grades_new RENAME TO grades;
CREATE TABLE notes_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL REFERENCES jobs(id),
    run_id INTEGER REFERENCES runs(id), kind TEXT NOT NULL, label TEXT NOT NULL, text TEXT NOT NULL,
    at TEXT NOT NULL, actor TEXT NOT NULL, test TEXT
);
INSERT INTO notes_new SELECT id, job_id, run_id, kind, label, text, at, COALESCE(actor, 'system'), test
                      FROM notes ORDER BY id;
DELETE FROM sqlite_sequence WHERE name = 'notes_new';
UPDATE sqlite_sequence SET name = 'notes_new' WHERE name = 'notes';  -- ids are never used again
DROP TABLE notes;
ALTER TABLE notes_new RENAME TO notes;
CREATE TABLE issue_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER NOT NULL REFERENCES issues(id),
    title TEXT NOT NULL, body TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL
);
INSERT INTO issue_revisions (issue_id, title, body, actor, at)
    SELECT id, title, body, 'system', updated_at FROM issues ORDER BY id;
""",
    16: """
ALTER TABLE qa_checks ADD COLUMN judgement TEXT CHECK (judgement IN ('wrong', 'right'));
ALTER TABLE qa_checks ADD COLUMN judgement_reason TEXT;
ALTER TABLE qa_checks ADD COLUMN judgement_acted_at TEXT;
""",
}


def storable(value: int) -> bool:
    """Whether SQLite can store this integer (64 bits)."""
    return -2**63 <= value < 2**63


def row_by_id(conn: sqlite3.Connection, table: str, row_id: int) -> sqlite3.Row | None:
    """The row of `table` with this id, or None. An id SQLite cannot store (64 bits) is one that does not exist."""
    if not storable(row_id):
        return None
    return conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()


class Database:
    """Embedded SQLite file. One connection per transaction."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            empty = conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
            if version != SCHEMA_VERSION and version not in MIGRATIONS and not (version == 0 and empty):
                # Checked before anything is written, so the file stays as it was.
                raise RuntimeError(f"{self.path} has schema version {version}; this server needs {SCHEMA_VERSION}")
            steps = "" if empty else "".join(MIGRATIONS[v] for v in range(version, SCHEMA_VERSION))
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(f"BEGIN; {steps} {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        # BEGIN IMMEDIATE takes the write lock up front, so read-check-write
        # sequences (state transitions) are atomic.
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
