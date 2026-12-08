import sqlite3
from contextlib import closing

import pytest

from board.core.db import Database


def test_five_tables(tmp_path):
    Database(tmp_path / "a.db")
    db = Database(tmp_path / "a.db")  # opening again is fine
    with db.transaction() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert names == {"projects", "jobs", "runs", "events", "tokens"}


def test_a_version_3_db_is_upgraded(tmp_path):
    path = tmp_path / "v3.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE jobs (id INTEGER PRIMARY KEY, project_id, state);
            CREATE TABLE runs (id INTEGER PRIMARY KEY, job_id);
            INSERT INTO jobs VALUES (1, 'p', 'released'); INSERT INTO runs VALUES (1, 1);
            PRAGMA user_version = 3;""")
    Database(path)
    with Database(path).transaction() as conn:
        assert conn.execute("SELECT light FROM jobs").fetchone()[0] == 0
        assert tuple(conn.execute("SELECT kind, key FROM runs").fetchone()) == ("implement", None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4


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
