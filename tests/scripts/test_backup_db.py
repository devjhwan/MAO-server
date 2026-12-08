"""scripts/backup_db.py: consistent copy of a live WAL-mode board DB."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "backup_db.py"


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60)


def test_backup_of_a_live_wal_db(client, add, tmp_path):
    src, dst = tmp_path / "test.db", tmp_path / "out" / "copy.db"
    dst.parent.mkdir()
    dst.write_bytes(b"old")
    with closing(sqlite3.connect(src, isolation_level=None)) as holder:
        # An open connection keeps recent commits in the WAL, like a running server.
        holder.execute("SELECT count(*) FROM jobs").fetchone()
        add("survives the backup")
        assert Path(f"{src}-wal").stat().st_size > 0
        result = _run(src, dst)
    assert result.returncode == 0, result.stderr
    with closing(sqlite3.connect(dst)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT title FROM jobs").fetchone()[0] == "survives the backup"
    assert not Path(f"{dst}-wal").exists() and not Path(f"{dst}.tmp").exists()


def test_backup_errors_exit_1_and_leave_no_file(tmp_path):
    missing = _run(tmp_path / "nope.db", tmp_path / "copy.db")
    assert missing.returncode == 1 and "no database" in missing.stderr
    assert not (tmp_path / "nope.db").exists() and not (tmp_path / "copy.db").exists()

    src = tmp_path / "a.db"
    with closing(sqlite3.connect(src)) as conn:
        conn.execute("CREATE TABLE t (x)")
    same = _run(src, src)
    assert same.returncode == 1 and "same file" in same.stderr
