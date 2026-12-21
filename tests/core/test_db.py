import sqlite3
from contextlib import closing

import pytest

from board.core.db import SCHEMA, Database

# The schema at version 15, before events was one log for projects, jobs and issues and qa.yml checks were judged.
_JUDGEMENT = SCHEMA[SCHEMA.index("\n    -- A person's judgement"):SCHEMA.index("\n);\nCREATE INDEX IF NOT EXISTS idx_qa_checks_run")]
SCHEMA_15 = SCHEMA[:SCHEMA.index("-- What happened to")].replace(_JUDGEMENT, "").replace("error      TEXT,", "error      TEXT") + """
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, job_id INTEGER, type TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '', actor TEXT, at TEXT NOT NULL
);
""" + SCHEMA[SCHEMA.index("-- Measurement."):].replace("NOT NULL             -- token name, or 'system'", "").replace(
    "actor  TEXT NOT NULL,      -- token name, or 'system'", "actor  TEXT,")


def test_tables(tmp_path):
    Database(tmp_path / "a.db")
    db = Database(tmp_path / "a.db")  # opening again is fine
    with db.transaction() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert names == {"projects", "jobs", "runs", "events", "tokens", "grades", "notes", "issues", "qa_checks",
                     "issue_revisions"}


@pytest.mark.parametrize("version", [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])
def test_an_older_db_is_upgraded(tmp_path, version):
    path = tmp_path / "old.db"
    v4 = ", light INTEGER NOT NULL DEFAULT 0" if version >= 4 else ""
    v4 += ", revises INTEGER" if version >= 5 else ""
    v4 += ", issue_id INTEGER" if version >= 7 else ""
    v4 += ", start_refused_at, start_retry_at" if version >= 12 else ""
    v4 += ", stage TEXT NOT NULL DEFAULT 'implement'" if version >= 14 else ""
    v4 += ", summary TEXT NOT NULL DEFAULT ''" if version >= 15 else ""
    runs = ", kind TEXT NOT NULL DEFAULT 'implement', key TEXT" if version >= 4 else ""
    runs += ", input_tokens, output_tokens, cache_write_tokens, cache_read_tokens, cost_usd" if version >= 6 else ""
    projects = ", qa INTEGER NOT NULL DEFAULT 1" if version >= 8 else ""
    projects += ", description TEXT NOT NULL DEFAULT ''" if version >= 13 else ""
    notes = (f"CREATE TABLE notes (id INTEGER PRIMARY KEY, job_id, run_id, kind, label, text, at, actor"
             f"{', test' if version >= 9 else ''});"
             " INSERT INTO notes (job_id, kind, label, text, at) VALUES (1, 'bug', 'person', 'x', 'now');"
             if version >= 8 else "")
    dispatched = ", dispatched_at" if version >= 10 else ""
    started = ", '2026-01-01T00:00:00Z'" * (2 if version >= 10 else 1)
    checks = (f"CREATE TABLE qa_checks (id INTEGER PRIMARY KEY, run_id, sha, ref, started_at, url, passed, result, error"
              f"{dispatched}); INSERT INTO qa_checks (run_id, sha, ref, started_at{dispatched})"
              f" VALUES (1, 'a', 'main'{started});" if version >= 9 else "")
    issues = ("CREATE TABLE issues (id INTEGER PRIMARY KEY AUTOINCREMENT, project_ids, title, body, state, close_reason,"
              f" created_at, updated_at, closed_at{', parent_id' if version >= 11 else ''});"
              " INSERT INTO issues (project_ids, title, body, state, created_at, updated_at)"
              " VALUES ('[\"p\"]', 't', 'b', 'open', 'now', 'now');" if version >= 7 else "")
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"""
            CREATE TABLE projects (id TEXT PRIMARY KEY{projects});
            CREATE TABLE jobs (id INTEGER PRIMARY KEY, project_id, state, detail TEXT NOT NULL DEFAULT ''{v4});
            CREATE TABLE runs (id INTEGER PRIMARY KEY, job_id, pr, head_sha{runs});
            CREATE TABLE events (id INTEGER PRIMARY KEY, project_id, job_id, type, detail, actor, at);
            INSERT INTO projects (id) VALUES ('p');
            INSERT INTO jobs (id, project_id, state{", stage" if version >= 14 else ""})
                VALUES (1, 'p', 'released'{", 'done'" if version >= 14 else ""}); INSERT INTO runs (id, job_id) VALUES (1, 1);
            {notes}
            {checks}
            {issues}
            PRAGMA user_version = {version};""")
    Database(path)
    with Database(path).transaction() as conn:
        assert tuple(conn.execute("SELECT light, revises, issue_id, start_refused_at, start_retry_at, stage, summary"
                                         " FROM jobs").fetchone()) == (0, None, None, None, None, "done", "")
        assert [r[0] for r in conn.execute("SELECT parent_id FROM issues")] == ([None] if version >= 7 else [])
        assert tuple(conn.execute("SELECT kind, key FROM runs").fetchone()) == ("implement", None)
        assert conn.execute("SELECT input_tokens, cost_usd FROM runs").fetchone()[0] is None
        assert tuple(conn.execute("SELECT qa, description FROM projects").fetchone()) == (1, "")
        assert [tuple(r) for r in conn.execute("SELECT test, actor FROM notes")] == (
            [(None, "system")] if version >= 8 else [])
        assert [r[0] for r in conn.execute("SELECT title FROM issue_revisions")] == (["t"] if version >= 7 else [])
        assert [r[0] for r in conn.execute("SELECT dispatched_at FROM qa_checks")] == (
            ["2026-01-01T00:00:00Z"] if version >= 9 else []), "a check started before is not started again"
        assert [tuple(r) for r in conn.execute("SELECT judgement, judgement_reason, judgement_acted_at FROM qa_checks")] == (
            [(None, None, None)] if version >= 9 else [])
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 17


def test_version_16_checks_can_be_judged(tmp_path):
    path = tmp_path / "v16.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"""{SCHEMA.replace(_JUDGEMENT, "").replace("error      TEXT,", "error      TEXT")}
            PRAGMA user_version = 16;
            INSERT INTO qa_checks (run_id, sha, ref, started_at, passed) VALUES (1, 'a', 'main', 'now', 0);""")
    with Database(path).transaction() as conn:
        assert tuple(conn.execute("SELECT passed, judgement, judgement_reason, judgement_acted_at FROM qa_checks")
                     .fetchone()) == (0, None, None, None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 17


@pytest.mark.parametrize("version", [0, 2])
def test_a_db_of_another_version_is_refused_and_left_unchanged(tmp_path, version):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"CREATE TABLE tasks (id); PRAGMA user_version = {version};")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match=f"schema version {version}"):
        Database(path)
    assert path.read_bytes() == before


def test_a_failed_transaction_leaves_nothing(tmp_path):
    db = Database(tmp_path / "a.db")
    with pytest.raises(ZeroDivisionError), db.transaction(write=True) as conn:
        conn.execute("INSERT INTO events (item_type, item_id, action, actor, at) VALUES ('job', '1', 't', 'system', 'now')")
        1 / 0
    with db.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_stored_jobs_get_a_stage(tmp_path):
    """A version 13 DB: the stage of each job from its state, its latest implement run and its QA session's checks."""
    path = tmp_path / "v13.db"
    stage_column = SCHEMA[SCHEMA.index("    stage "):SCHEMA.index("    release_pr")]
    summary_column = SCHEMA[SCHEMA.index("    summary    "):SCHEMA.index("    criteria ")]
    jobs = [  # state, detail, light, project qa, runs as (kind, pr, head_sha, qa.yml checks as (sha, passed)), events,
        # stage
        ("queued", "", 0, 1, [], [], "implement"),
        ("running", "", 0, 1, [("implement", None, None, [])], [], "implement"),
        ("staged", "", 0, 1, [("implement", 1, "a", [])], [], "release"),
        ("released", "", 0, 1, [("implement", 1, "a", [])], [], "done"),
        ("failed", "no pull request in time", 0, 1, [("implement", None, None, [])], [], "implement"),
        ("cancelled", "", 0, 1, [], [], "implement"),
        ("checking", "test: pending", 0, 1, [("implement", 1, "a", [])], [], "ci"),
        ("failed", "not ready in time: test: failure", 0, 1, [("implement", 1, "a", [])], [], "ci"),
        ("cancelled", "", 0, 1, [("qa", 1, "a", []), ("implement", 2, "b", [])], [], "ci"),  # QA of an earlier run
        ("checking", "a QA session is checking it", 0, 1, [("implement", 1, "a", []), ("qa", 1, "a", [])], [], "qa"),
        ("failed", "not ready in time", 0, 1, [("implement", 1, "a", []), ("break", 1, "a", [("a", 0)])], [], "qa"),
        ("cancelled", "", 0, 1, [("implement", 1, "b", []), ("qa", 1, "a", [("a", 1)])], [], "qa"),  # passed on older head
        ("checking", "GitHub refused the merge (409)", 0, 1, [("implement", 1, "a", []), ("qa", 1, "a", [("a", 1)])], [],
         "merge"),
        ("checking", "needs a person to merge: changes .github/x", 0, 1, [("implement", 1, "a", [])], [], "merge"),
        ("failed", "not ready in time", 1, 1, [("implement", 1, "a", []), ("qa", 1, "a", [])], [], "ci"),  # light
        ("cancelled", "", 0, 0, [("implement", 1, "a", []), ("qa", 1, "a", [])], [], "ci"),  # project without QA
        ("cancelled", "", 0, 1, [("implement", 1, "a", [])], ["queued", "running", "checking", "failed", "queued",
                                                               "cancelled"], "implement"),  # retried, then cancelled
        ("cancelled", "", 0, 1, [("implement", 1, "a", [])], ["queued", "running", "checking", "cancelled"], "ci"),
    ]
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"{SCHEMA_15.replace(stage_column, '').replace(summary_column, '')} PRAGMA user_version = 13;")
        for n, (state, detail, light, qa, runs, events, _) in enumerate(jobs):
            project = f"p{n}"  # one active job per project
            conn.execute("INSERT INTO projects (id, name, repo, routine_id, staging_branch, main_branch, checks, created_at,"
                         " qa) VALUES (?, 'P', ?, 't', 'staging', 'main', '[]', 'now', ?)", (project, f"me/{project}", qa))
            job_id = conn.execute("INSERT INTO jobs (project_id, title, request, criteria, depends, state, detail, light,"
                                  " created_at, updated_at) VALUES (?, 't', 'r', '[]', '[]', ?, ?, ?, 'now', 'now')",
                                  (project, state, detail, light)).lastrowid
            for type_ in events:
                conn.execute("INSERT INTO events (project_id, job_id, type, at) VALUES (?, ?, ?, 'now')",
                             (project, job_id, type_))
            for kind, pr, sha, checks in runs:
                run_id = conn.execute("INSERT INTO runs (job_id, kind, pr, head_sha, started_at) VALUES (?, ?, ?, ?, 'now')",
                                      (job_id, kind, pr, sha)).lastrowid
                for check_sha, passed in checks:
                    conn.execute("INSERT INTO qa_checks (run_id, sha, ref, started_at, passed) VALUES (?, ?, 'main', 'now', ?)",
                                 (run_id, check_sha, passed))
        conn.commit()
    with Database(path).transaction() as conn:
        assert [r[0] for r in conn.execute("SELECT stage FROM jobs ORDER BY id")] == [j[-1] for j in jobs]


def test_version_15_events_become_one_log(tmp_path):
    """Job and project events keep id, order, detail and at; NULL actors become system; every issue gets a revision."""
    path = tmp_path / "v15.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"""{SCHEMA_15} PRAGMA user_version = 15;
            INSERT INTO projects (id, name, repo, routine_id, staging_branch, main_branch, checks, created_at)
                VALUES ('p', 'P', 'me/p', 't', 'staging', 'main', '[]', 'now');
            INSERT INTO jobs (id, project_id, title, request, criteria, depends, state, created_at, updated_at)
                VALUES (7, 'p', 't', 'r', '[]', '[]', 'queued', 'now', 'now');
            INSERT INTO runs (id, job_id, started_at) VALUES (1, 7, 'now');
            INSERT INTO events (id, project_id, job_id, type, detail, actor, at) VALUES
                (1, 'p', NULL, 'project_created', '', 'admin-env', '2026-01-01T00:00:00Z'),
                (3, 'p', 7, 'queued', '', 'write', '2026-01-01T00:00:01Z'),
                (5, 'p', 7, 'running', '', NULL, '2026-01-01T00:00:02Z'),
                (6, 'p', NULL, 'project_updated', '{{"qa": false}}', NULL, '2026-01-01T00:00:03Z');
            INSERT INTO sqlite_sequence (name, seq) SELECT 'events', 9 WHERE NOT EXISTS
                (SELECT 1 FROM sqlite_sequence WHERE name = 'events');
            UPDATE sqlite_sequence SET seq = 9 WHERE name = 'events';
            INSERT INTO grades (job_id, code, commit_sha, tests_commit, passed, failed, invalid, at, actor)
                VALUES (7, 'single', 'a', 'b', 1, 0, 0, 'now', NULL), (7, 'final', 'a', 'b', 1, 0, 0, 'now', 'measure');
            INSERT INTO notes (job_id, kind, label, text, at, actor) VALUES (7, 'bug', 'person', 'x', 'now', NULL);
            INSERT INTO issues (id, project_ids, title, body, state, created_at, updated_at) VALUES
                (1, '["p"]', 'One', 'first body', 'open', 'c1', 'u1'), (2, '["p"]', 'Two', 'second', 'open', 'c2', 'u2');
        """)
    db = Database(path)
    with db.transaction(write=True) as conn:
        assert [tuple(r) for r in conn.execute("SELECT * FROM events ORDER BY id")] == [
            (1, "project", "p", "created", "", "admin-env", "2026-01-01T00:00:00Z"),
            (3, "job", "7", "queued", "", "write", "2026-01-01T00:00:01Z"),
            (5, "job", "7", "running", "", "system", "2026-01-01T00:00:02Z"),
            (6, "project", "p", "updated", '{"qa": false}', "system", "2026-01-01T00:00:03Z"),
        ]
        assert [r[0] for r in conn.execute("SELECT actor FROM grades ORDER BY id")] == ["system", "measure"]
        assert [r[0] for r in conn.execute("SELECT actor FROM notes")] == ["system"]
        assert [tuple(r) for r in conn.execute("SELECT issue_id, title, body, actor, at FROM issue_revisions ORDER BY id")] == [
            (1, "One", "first body", "system", "u1"), (2, "Two", "second", "system", "u2")]
        new_id = conn.execute("INSERT INTO events (item_type, item_id, action, actor, at)"
                              " VALUES ('job', '7', 'x', 'system', 'now')").lastrowid
        assert new_id == 10, "ids of deleted events are not used again"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO events (item_type, item_id, action, at) VALUES ('job', '7', 'x', 'now')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO events (item_type, item_id, action, actor, at) VALUES ('run', '1', 'x', 'system', 'now')")
