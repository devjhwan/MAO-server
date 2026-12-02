"""scripts/backup_db.py: consistent copy of a live WAL-mode board DB."""

import importlib.util
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from helpers import make_wf

from board.main import create_app

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "backup_db.py"

_spec = importlib.util.spec_from_file_location("backup_db_script", SCRIPT)
backup_db = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup_db)


def _tables(path):
    with closing(sqlite3.connect(path)) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60)


def test_backup_of_a_live_wal_db_opens_with_all_tables(client, tmp_path):
    src = tmp_path / "test.db"  # the running app's DB (board_fixtures.client)
    # A second open connection that never checkpoints keeps recent commits in the WAL,
    # like a running server, and holds a read transaction during the backup.
    with closing(sqlite3.connect(src, isolation_level=None)) as holder:
        holder.execute("PRAGMA wal_autocheckpoint = 0")
        assert holder.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        holder.execute("BEGIN")
        holder.execute("SELECT count(*) FROM tasks").fetchone()
        holder.execute("COMMIT")
        task = make_wf(client, title="survives the backup")
        wal = Path(f"{src}-wal")
        assert wal.exists() and wal.stat().st_size > 0
        holder.execute("BEGIN")
        holder.execute("SELECT count(*) FROM tasks").fetchone()

        dst = tmp_path / "out" / "copy.db"
        result = _run(src, dst)
        holder.execute("COMMIT")
    assert result.returncode == 0, result.stderr

    expected = {
        "projects", "project_repos", "workflows", "workflow_depends", "workflow_repos", "criteria",
        "tasks", "requests", "events", "task_aliases", "counters", "api_tokens",
    }
    assert expected <= _tables(src)
    assert _tables(dst) == _tables(src)
    with closing(sqlite3.connect(dst)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT title FROM workflows WHERE id = ?", (task["id"],)).fetchone()[0] == "survives the backup"
    assert not Path(f"{dst}-wal").exists() and not Path(f"{dst}.tmp").exists()

    # The copy boots the board and serves the workflow.
    with TestClient(create_app(dst)) as copy_client:
        assert copy_client.get(f"/workflows/{task['id']}").json()["title"] == "survives the backup"


def test_backup_replaces_an_existing_destination(client, tmp_path):
    task = make_wf(client)
    dst = tmp_path / "copy.db"
    dst.write_bytes(b"old")
    backup_db.backup(tmp_path / "test.db", dst)
    with closing(sqlite3.connect(dst)) as conn:
        assert conn.execute("SELECT count(*) FROM workflows WHERE id = ?", (task["id"],)).fetchone()[0] == 1


def test_backup_errors_exit_1_and_leave_no_file(tmp_path):
    missing = _run(tmp_path / "nope.db", tmp_path / "copy.db")
    assert missing.returncode == 1 and "no database" in missing.stderr
    assert not (tmp_path / "nope.db").exists() and not (tmp_path / "copy.db").exists()

    src = tmp_path / "a.db"
    with closing(sqlite3.connect(src)) as conn:
        conn.execute("CREATE TABLE t (x)")
    same = _run(src, src)
    assert same.returncode == 1 and "same file" in same.stderr
