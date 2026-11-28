"""Project keys for projects created before `key` existed (filled once at startup)."""

import logging
import re
import sqlite3

from board.core.fields import PROJECT_KEY_PATTERN, RESERVED_PROJECT_KEYS

log = logging.getLogger("mao")
_KEY_RE = re.compile(PROJECT_KEY_PATTERN)


def derive_key(project_id: str, taken: set[str]) -> str:
    """Deterministic key from a project id: initials of the '-' parts (or the single
    part), uppercased, at most 6 chars; a number suffix if reserved or taken."""
    parts = [p for p in project_id.split("-") if p]
    base = "".join(p[0] for p in parts) if len(parts) > 1 else parts[0]
    base = base.upper()[:6]
    if base[0].isdigit():
        base = ("P" + base)[:6]
    if len(base) == 1:
        base += "X"
    key, n = base, 2
    while key in RESERVED_PROJECT_KEYS or key in taken:
        key = base[: 6 - len(str(n))] + str(n)
        n += 1
    return key


def parse_project_keys(raw: str) -> dict[str, str]:
    """Parse MAO_PROJECT_KEYS ("id=KEY,id=KEY"); keys are uppercased, not yet validated."""
    keys: dict[str, str] = {}
    for item in (x.strip() for x in raw.split(",")):
        if not item:
            continue
        project_id, sep, key = (s.strip() for s in item.partition("="))
        if not sep or not project_id or not key:
            raise RuntimeError(f"MAO_PROJECT_KEYS: bad entry {item!r}, expected id=KEY")
        if project_id in keys:
            raise RuntimeError(f"MAO_PROJECT_KEYS: project {project_id} listed twice")
        keys[project_id] = key.upper()
    return keys


def backfill_keys(conn: sqlite3.Connection, raw_env: str) -> None:
    """Give every project with a NULL key one: from MAO_PROJECT_KEYS, else derived.
    Raises RuntimeError (before writing) if an env key is invalid. Does not bump
    version/updated_at: this completes the schema, it is not a user change."""
    wanted = parse_project_keys(raw_env)
    rows = conn.execute("SELECT id FROM projects WHERE key IS NULL ORDER BY created_at, id").fetchall()
    missing = [r["id"] for r in rows]
    known = {r["id"] for r in conn.execute("SELECT id FROM projects")}
    for project_id in wanted.keys() - known:
        log.warning("MAO_PROJECT_KEYS: unknown project %s ignored", project_id)

    owners = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM projects WHERE key IS NOT NULL")}
    assigned: dict[str, str] = {}
    for project_id in missing:  # env keys first, so derived keys never take them
        if (key := wanted.get(project_id)) is None:
            continue
        if not _KEY_RE.match(key):
            raise RuntimeError(f"MAO_PROJECT_KEYS: project {project_id}: key {key} must match {PROJECT_KEY_PATTERN}")
        if key in RESERVED_PROJECT_KEYS:
            raise RuntimeError(f"MAO_PROJECT_KEYS: project {project_id}: key {key} is reserved")
        if key in owners:
            raise RuntimeError(f"MAO_PROJECT_KEYS: project {project_id}: key {key} is already used by project {owners[key]}")
        owners[key] = project_id
        assigned[project_id] = key
    for project_id in missing:
        if project_id in assigned:
            continue
        key = derive_key(project_id, set(owners))
        owners[key] = project_id
        assigned[project_id] = key
        log.warning("project %s got derived key %s; set MAO_PROJECT_KEYS to choose", project_id, key)
    for project_id in missing:
        conn.execute("UPDATE projects SET key = ? WHERE id = ?", (assigned[project_id], project_id))
