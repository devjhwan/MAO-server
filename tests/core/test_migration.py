"""Startup migration of legacy TK- task ids to <KEY>-<n> (docs/design/task-ids.md 5.8)."""

import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from board.core import config, migrations
from board.main import create_app
from helpers import get, history

# Schema as it was before project keys and task aliases (copy, so later schema
# changes don't silently change what "old" means here).
LEGACY_DDL = """
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, num INTEGER NOT NULL UNIQUE, status TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'MEDIUM', assignee TEXT, goal TEXT NOT NULL, context TEXT NOT NULL,
    input_files TEXT NOT NULL, constraints TEXT NOT NULL, acceptance_criteria TEXT NOT NULL,
    artifacts TEXT NOT NULL DEFAULT '[]', reviewer TEXT, review_notes TEXT NOT NULL DEFAULT '',
    review_rejected_count INTEGER NOT NULL DEFAULT 0, project_id TEXT, lease_id TEXT, lease_expires_at TEXT,
    lease_expired_count INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE task_depends (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on TEXT NOT NULL REFERENCES tasks(id),
    position INTEGER NOT NULL,
    PRIMARY KEY (task_id, depends_on)
);
CREATE INDEX idx_task_depends_on ON task_depends(depends_on);
CREATE INDEX idx_tasks_lease ON tasks(status, lease_expires_at);
CREATE INDEX idx_tasks_project ON tasks(project_id, status);
CREATE TABLE task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, type TEXT NOT NULL, actor TEXT,
    version INTEGER NOT NULL, changes TEXT NOT NULL, meta TEXT, at TEXT NOT NULL
);
CREATE INDEX idx_task_events_task ON task_events(task_id, id);
CREATE TABLE projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, repo_path TEXT NOT NULL, default_branch TEXT,
    context TEXT NOT NULL DEFAULT '', setup TEXT NOT NULL DEFAULT '[]', test_command TEXT NOT NULL DEFAULT '',
    conventions TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""

OLD_TS = "2025-06-01T00:00:00Z"
CONTEXT = "follow up on TK-0001, see mao/tk-0001"
ARTIFACT = "git+file://C:/r/ms#mao/tk-0001"

# (id, num, project, status, version, depends, lease_id): the 5.8 example plus a leased task.
# TK-0006 was deleted: no row, only events.
TASKS = [
    ("TK-0001", 1, "mao-server", "DONE", 3, [], None),
    ("TK-0002", 2, "mao-server", "TODO", 3, ["TK-0001"], None),
    ("TK-0003", 3, None, "IN_PROGRESS", 2, [], "lease-1"),
    ("TK-0004", 4, "mao-server", "TODO", 1, [], None),
    ("TK-0005", 5, None, "WAITING", 2, ["TK-0003"], None),
]


def legacy_db(path):
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript(LEGACY_DDL)
        conn.execute(
            "INSERT INTO projects (id, name, repo_path, version, created_at, updated_at) VALUES (?, ?, ?, 2, ?, ?)",
            ("mao-server", "MAO server", "C:/r/ms", OLD_TS, OLD_TS),
        )
        for task_id, num, project, status, version, depends, lease in TASKS:
            conn.execute(
                "INSERT INTO tasks (id, num, status, assignee, goal, context, input_files, constraints,"
                " acceptance_criteria, artifacts, project_id, lease_id, lease_expires_at, version, created_at,"
                " updated_at) VALUES (?, ?, ?, 'w', ?, ?, '[]', '[]', '[]', ?, ?, ?, ?, ?, ?, ?)",
                (task_id, num, status, f"goal of {task_id}", CONTEXT, json.dumps([ARTIFACT]), project, lease,
                 "2099-01-01T00:00:00Z" if lease else None, version, OLD_TS, OLD_TS),
            )
            for pos, dep in enumerate(depends):
                conn.execute("INSERT INTO task_depends (task_id, depends_on, position) VALUES (?, ?, ?)", (task_id, dep, pos))
            conn.execute(
                "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at) VALUES (?, 'created', 'o', 1, ?, NULL, ?)",
                (task_id, json.dumps({"status": [None, "TODO"]}), OLD_TS),
            )
        conn.execute(
            "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at) VALUES ('TK-0005', 'waiting', 'system', 2, ?, ?, ?)",
            (json.dumps({"status": ["TODO", "WAITING"]}), json.dumps({"trigger": "TK-0003", "pending": ["TK-0003"]}), OLD_TS),
        )
        for type_, version in (("created", 1), ("deleted", 2)):
            conn.execute(
                "INSERT INTO task_events (task_id, type, actor, version, changes, meta, at) VALUES ('TK-0006', ?, 'o', ?, '{}', NULL, ?)",
                (type_, version, OLD_TS),
            )
        conn.execute("INSERT INTO counters (name, value) VALUES ('task', 6)")
    conn.close()
    return path


def dump(path):
    """Every row of the task tables plus user_version, for before/after comparisons."""
    conn = sqlite3.connect(path)
    try:
        tables = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall()
                  for t in ("tasks", "task_depends", "counters")}
        # Legacy columns only: startup adds task_events.token (NULL) before the data
        # migration, outside its transaction, like projects.key.
        tables["task_events"] = conn.execute(
            "SELECT id, task_id, type, actor, version, changes, meta, at FROM task_events ORDER BY 1, 2").fetchall()
        aliases = conn.execute("SELECT name FROM sqlite_master WHERE name = 'task_aliases'").fetchone()
        tables["task_aliases"] = conn.execute("SELECT * FROM task_aliases ORDER BY 1").fetchall() if aliases else []
        tables["user_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
        return tables
    finally:
        conn.close()


@pytest.fixture
def migrated(tmp_path, monkeypatch, clock, caplog):
    monkeypatch.setattr(config, "PROJECT_KEYS", "mao-server=MS")
    path = legacy_db(tmp_path / "old.db")
    with caplog.at_level(logging.WARNING, logger="mao"):
        app = create_app(path)
    with TestClient(app) as c:
        yield c, path


def test_ids_follow_num_order_per_project(migrated):
    c, _ = migrated
    tasks = {t["former_ids"][0]: t for t in c.get("/tasks").json()}
    assert {old: (t["id"], t["project_id"]) for old, t in tasks.items()} == {
        "TK-0001": ("MS-1", "mao-server"),
        "TK-0002": ("MS-2", "mao-server"),
        "TK-0003": ("INBOX-1", "inbox"),
        "TK-0004": ("MS-3", "mao-server"),
        "TK-0005": ("INBOX-2", "inbox"),
    }
    assert get(c, "MS-2")["depends"] == ["MS-1"]
    assert get(c, "MS-1")["dependents"] == ["MS-2"]
    assert get(c, "INBOX-2")["depends"] == ["INBOX-1"]


def test_rows_keep_num_status_lease_text_and_artifacts(migrated):
    _, path = migrated
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT id, num, status, lease_id, context, artifacts, version, updated_at FROM tasks ORDER BY num"
        ).fetchall()
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id IS NULL").fetchone()[0] == 0
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("MS-1", 1, "DONE", None), ("MS-2", 2, "TODO", None), ("INBOX-1", 3, "IN_PROGRESS", "lease-1"),
        ("MS-3", 4, "TODO", None), ("INBOX-2", 5, "WAITING", None),
    ]
    assert all(r[4] == CONTEXT and json.loads(r[5]) == [ARTIFACT] for r in rows)
    # version + 1, updated_at = migration time (clock fixture).
    assert [r[6] for r in rows] == [4, 4, 3, 2, 3]
    assert {r[7] for r in rows} == {"2026-01-01T00:00:00Z"}


def test_history_moves_under_new_id_with_one_id_changed(migrated):
    c, _ = migrated
    events = history(c, "INBOX-2")
    assert [e["type"] for e in events] == ["created", "waiting", "id_changed"]
    assert {e["task_id"] for e in events} == {"INBOX-2"}
    # Old events' changes/meta keep the old ids (Q7).
    assert events[1]["meta"] == {"trigger": "TK-0003", "pending": ["TK-0003"]}
    last = events[-1]
    assert last == {
        "id": last["id"], "task_id": "INBOX-2", "type": "id_changed", "actor": "system",
        "version": get(c, "INBOX-2")["version"],
        "changes": {"id": ["TK-0005", "INBOX-2"], "project_id": [None, "inbox"]},
        "meta": None, "at": "2026-01-01T00:00:00Z", "token": None,
    }
    ms1 = history(c, "MS-1")
    assert [e["type"] for e in ms1] == ["created", "id_changed"]
    assert ms1[-1]["changes"] == {"id": ["TK-0001", "MS-1"]}  # project unchanged
    all_changed = [e for e in c.get("/events", params={"limit": 500}).json() if e["type"] == "id_changed"]
    assert sorted(e["task_id"] for e in all_changed) == ["INBOX-1", "INBOX-2", "MS-1", "MS-2", "MS-3"]


def test_old_and_lowercase_ids_resolve(migrated):
    c, _ = migrated
    t = get(c, "TK-0002")
    assert (t["id"], t["former_ids"], t["project_id"], t["depends"], t["version"]) == (
        "MS-2", ["TK-0002"], "mao-server", ["MS-1"], 4)
    assert get(c, "ms-2")["id"] == "MS-2"
    assert get(c, "tk-0003")["id"] == "INBOX-1"
    assert [e["task_id"] for e in history(c, "TK-0003")] == ["INBOX-1", "INBOX-1"]
    assert {e["task_id"] for e in c.get("/events", params={"task_id": "TK-0005"}).json()} == {"INBOX-2"}


def test_deleted_task_history_stays_under_old_id(migrated):
    c, path = migrated
    events = history(c, "TK-0006")
    assert [(e["task_id"], e["type"]) for e in events] == [("TK-0006", "created"), ("TK-0006", "deleted")]
    assert c.get("/tasks/TK-0006").status_code == 404
    assert ("TK-0006",) not in dump(path)["task_aliases"]


def test_next_ids_continue_and_dependents_inherit_inbox(migrated):
    c, _ = migrated
    r = c.post("/tasks", json={"goal": "next", "assignee": "w", "project_id": "mao-server"})
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "MS-4"
    # No project_id: inherits the project of its dependent (a migrated, formerly unscoped task).
    r = c.post("/tasks", json={"goal": "blocker", "assignee": "w", "dependents": ["TK-0005"]})
    assert r.status_code == 201, r.text
    assert (r.json()["id"], r.json()["project_id"]) == ("INBOX-3", "inbox")
    assert get(c, "INBOX-2")["depends"] == ["INBOX-1", "INBOX-3"]


def test_leased_task_is_warned_about(migrated, caplog):
    warnings = [r.getMessage() for r in caplog.get_records("setup") if r.levelno == logging.WARNING]
    assert any("tasks with an active lease: TK-0003 " in m for m in warnings), warnings


def test_second_startup_is_a_no_op(migrated, clock):
    _, path = migrated
    before = dump(path)
    clock.advance(3600)
    with TestClient(create_app(path)) as c:
        assert get(c, "MS-1")["version"] == 4
    assert dump(path) == before


def test_new_db_only_sets_version(tmp_path):
    path = tmp_path / "new.db"
    with TestClient(create_app(path)) as c:
        assert c.get("/tasks").json() == []
    d = dump(path)
    assert d["user_version"] == 1 and d["task_events"] == [] and d["task_aliases"] == []


def test_failure_rolls_back_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_KEYS", "mao-server=MS")
    path = legacy_db(tmp_path / "old.db")
    before = dump(path)
    real = migrations._next_key_id
    calls = []

    def flaky(conn, key):
        calls.append(key)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return real(conn, key)

    monkeypatch.setattr(migrations, "_next_key_id", flaky)
    with pytest.raises(RuntimeError, match="boom"):
        create_app(path)
    after = dump(path)
    # Task tables, counters and version exactly as before; no aliases written.
    assert {k: after[k] for k in before} == before
    assert after["user_version"] == 0

    monkeypatch.setattr(migrations, "_next_key_id", real)
    with TestClient(create_app(path)) as c:  # a later startup migrates normally
        assert get(c, "TK-0004")["id"] == "MS-3"
