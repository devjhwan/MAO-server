import sqlite3
from contextlib import closing

import pytest

from board.core.db import Database


def test_tables(tmp_path):
    Database(tmp_path / "a.db")
    db = Database(tmp_path / "a.db")  # opening again is fine
    with db.transaction() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert names == {"projects", "jobs", "runs", "events", "tokens", "grades", "notes", "issues", "qa_checks"}


@pytest.mark.parametrize("version", [3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
def test_an_older_db_is_upgraded(tmp_path, version):
    path = tmp_path / "old.db"
    v4 = ", light INTEGER NOT NULL DEFAULT 0" if version >= 4 else ""
    v4 += ", revises INTEGER" if version >= 5 else ""
    v4 += ", issue_id INTEGER" if version >= 7 else ""
    v4 += ", start_refused_at, start_retry_at" if version >= 12 else ""
    runs = ", kind TEXT NOT NULL DEFAULT 'implement', key TEXT" if version >= 4 else ""
    runs += ", input_tokens, output_tokens, cache_write_tokens, cache_read_tokens, cost_usd" if version >= 6 else ""
    projects = ", qa INTEGER NOT NULL DEFAULT 1" if version >= 8 else ""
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
            CREATE TABLE jobs (id INTEGER PRIMARY KEY, project_id, state{v4});
            CREATE TABLE runs (id INTEGER PRIMARY KEY, job_id{runs});
            INSERT INTO projects (id) VALUES ('p');
            INSERT INTO jobs (id, project_id, state) VALUES (1, 'p', 'released'); INSERT INTO runs (id, job_id) VALUES (1, 1);
            {notes}
            {checks}
            {issues}
            PRAGMA user_version = {version};""")
    Database(path)
    with Database(path).transaction() as conn:
        assert tuple(conn.execute("SELECT light, revises, issue_id, start_refused_at, start_retry_at FROM jobs")
                     .fetchone()) == (0, None, None, None, None)
        assert [r[0] for r in conn.execute("SELECT parent_id FROM issues")] == ([None] if version >= 7 else [])
        assert tuple(conn.execute("SELECT kind, key FROM runs").fetchone()) == ("implement", None)
        assert conn.execute("SELECT input_tokens, cost_usd FROM runs").fetchone()[0] is None
        assert tuple(conn.execute("SELECT qa, description FROM projects").fetchone()) == (1, "")
        assert [r[0] for r in conn.execute("SELECT test FROM notes")] == ([None] if version >= 8 else [])
        assert [r[0] for r in conn.execute("SELECT dispatched_at FROM qa_checks")] == (
            ["2026-01-01T00:00:00Z"] if version >= 9 else []), "a check started before is not started again"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13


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
        conn.execute("INSERT INTO events (project_id, type, at) VALUES ('p', 't', 'now')")
        1 / 0
    with db.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
