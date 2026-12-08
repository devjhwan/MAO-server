"""Startup on a DB file: a new one gets schema version 2, a task-board one is refused."""

import sqlite3

import pytest

from board.main import create_app


def user_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def test_new_db_starts_at_version_2(tmp_path):
    path = tmp_path / "new.db"
    create_app(path)
    assert user_version(path) == 2


@pytest.mark.parametrize("journal", ["delete", "wal"])
@pytest.mark.parametrize("version", [1, 0])
def test_task_board_db_is_refused_and_left_unchanged(tmp_path, version, journal):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(f"""
    PRAGMA journal_mode = {journal};
    CREATE TABLE tasks (id TEXT PRIMARY KEY, goal TEXT NOT NULL);
    INSERT INTO tasks VALUES ('MS-1', 'board works');
    PRAGMA user_version = {version};
    """)
    conn.close()
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match=rf"old\.db is a task-board DB \(user_version {version}\).*left unchanged"):
        create_app(path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["old.db"]
