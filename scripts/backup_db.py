"""Copy a SQLite DB consistently with the sqlite3 backup API.

Safe while the board is running: the backup reads a consistent snapshot that
includes committed pages still in the WAL. The copy is a single file in
rollback-journal mode (no -wal/-shm needed). Standard library only, so it runs
in a bare python image (docs/design/deploy.md 5.12).

Usage:
    python scripts/backup_db.py SRC DST
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def backup(src: str | Path, dst: str | Path) -> None:
    """Write a consistent copy of SRC to DST (replaced if it exists)."""
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        raise FileNotFoundError(f"no database at {src}")
    if dst.resolve() == src.resolve():
        raise ValueError("SRC and DST are the same file")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)
    # Read-only URI: never creates or changes SRC.
    with closing(sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as source:
        with closing(sqlite3.connect(tmp)) as target:
            source.backup(target)
            target.execute("PRAGMA journal_mode = DELETE")
            check = target.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"integrity check failed: {check}")
    tmp.replace(dst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("src", help="source SQLite DB (e.g. /data/mao.db)")
    parser.add_argument("dst", help="destination file")
    args = parser.parse_args(argv)
    try:
        backup(args.src, args.dst)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"backed up {args.src} -> {args.dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
