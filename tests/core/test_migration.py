"""Task board (user_version 1) -> workflows (2) at startup (docs/design/workflow-model.md 11)."""

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from board.main import create_app
from helpers import make_task, make_wf

V1_SCHEMA = (Path(__file__).parent / "v1_schema.sql").read_text(encoding="utf-8")
TS = "2026-01-01T00:00:00Z"


def v1_db(path, version=1, extra=""):
    conn = sqlite3.connect(path)
    conn.executescript(V1_SCHEMA + f"""
    INSERT INTO projects (id, key, name, repo_path, default_branch, context, setup, test_command, conventions, version, created_at, updated_at)
    VALUES ('inbox', 'INBOX', 'Inbox', '', NULL, 'catch-all', '[]', '', '[]', 1, '{TS}', '{TS}'),
           ('mao-server', 'MS', 'MAO Server', 'C:/Users/x/Projects/MAO-server', 'main', 'board', '["pip install -e ."]',
            'pytest -q', '["tests first"]', 3, '{TS}', '{TS}'),
           ('empty', 'EMP', 'Empty', '/srv/empty', NULL, '', '[]', '', '[]', 1, '{TS}', '{TS}');
    INSERT INTO statuses (id, kind, label, position, is_default, version, created_at, updated_at)
    VALUES ('TODO', 'ready', 'TODO', 20, 1, 1, '{TS}', '{TS}'), ('DONE', 'done', 'DONE', 60, 1, 1, '{TS}', '{TS}'),
           ('SHIPPED', 'done', 'SHIPPED', 70, 0, 1, '{TS}', '{TS}');
    INSERT INTO tasks (id, num, status, priority, assignee, goal, context, input_files, constraints, acceptance_criteria,
                       artifacts, reviewer, review_notes, review_rejected_count, project_id, version, created_at, updated_at)
    VALUES ('MS-1', 1, 'DONE', 'HIGH', 'coder', 'board works', 'ctx 1', '["C:/a.py"]', '["no deps"]', '["pytest passes"]',
            '["C:/a.py"]', 'reviewer', '', 1, 'mao-server', 4, '{TS}', '2026-01-02T00:00:00Z'),
           ('MS-2', 2, 'TODO', 'MEDIUM', 'coder', 'auth works', '', '[]', '[]', '[]', '[]', NULL, '', 0, 'mao-server', 1, '{TS}', '{TS}'),
           ('INBOX-1', 3, 'SHIPPED', 'LOW', 'human', 'decide', '', '[]', '[]', '[]', '[]', NULL, '', 0, 'inbox', 2, '{TS}', '{TS}');
    INSERT INTO task_depends (task_id, depends_on, position) VALUES ('MS-2', 'MS-1', 0);
    INSERT INTO task_events (id, task_id, type, actor, version, changes, meta, at, token)
    VALUES (7, 'MS-1', 'created', 'orchestrator', 1, '{{}}', NULL, '{TS}', 'team-a'),
           (8, 'MS-1', 'status_changed', 'coder', 2, '{{"status": ["TODO", "DONE"]}}', NULL, '{TS}', NULL),
           (9, 'GONE-1', 'deleted', 'x', 1, '{{}}', NULL, '{TS}', NULL);
    INSERT INTO task_aliases (old_id, new_id) VALUES ('TK-0001', 'MS-1');
    INSERT INTO counters (name, value) VALUES ('task', 3), ('key:MS', 2), ('key:INBOX', 1);
    INSERT INTO api_tokens (id, name, scope, hash, created_at) VALUES ('tok_1', 'old', 'write', 'h', '{TS}');
    {extra}
    PRAGMA user_version = {version};
    """)
    conn.close()
    return path


def tables(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def test_upgrade(tmp_path):
    path = v1_db(tmp_path / "old.db")
    with TestClient(create_app(path)) as c:
        ms = c.get("/projects/mao-server").json()
        assert ms["repos"] == [{"name": "mao-server", "path": "C:/Users/x/Projects/MAO-server", "default_branch": "main",
                                "setup": ["pip install -e ."], "test_command": "pytest -q"}]
        assert (ms["key"], ms["context"], ms["conventions"], ms["version"]) == ("MS", "board", ["tests first"], 3)
        assert c.get("/projects/inbox").json()["repos"] == []
        assert c.get("/workflows").json() == []  # legacy hidden by default
        legacy = c.get("/workflows", params={"include_legacy": True}).json()
        assert [(w["id"], w["state"], w["legacy"], w["title"]) for w in legacy] == [
            ("MS-W1", "done", True, "Legacy tasks"), ("INBOX-W1", "done", True, "Legacy tasks")]
        wf = c.get("/workflows/MS-W1").json()
        assert [(t["id"], t["state"], t["title"]) for t in wf["tasks"]] == [("MS-1", "done", "board works"), ("MS-2", "cancelled", "auth works")]
        ms1, ms2 = wf["tasks"]
        assert (ms1["constraints"], ms1["inputs"], ms1["artifacts"], ms1["former_ids"]) == (["no deps"], ["C:/a.py"], ["C:/a.py"], ["TK-0001"])
        assert ms1["legacy"] == {"status": "DONE", "priority": "HIGH", "assignee": "coder", "reviewer": "reviewer",
                                 "context": "ctx 1", "acceptance_criteria": ["pytest passes"], "review_notes": "",
                                 "review_rejected_count": 1, "depends": []}
        assert ms2["change_reason"] == "legacy: was TODO" and ms2["legacy"]["depends"] == ["MS-1"]
        assert c.get("/tasks/INBOX-1").json()["state"] == "done"  # a custom done status
        assert c.get("/tasks/tk-0001").json()["id"] == "MS-1"
        hist = c.get("/tasks/MS-1/history").json()
        assert [(e["id"], e["type"], e["token"], e["workflow_id"]) for e in hist] == [
            (7, "created", "team-a", "MS-W1"), (8, "status_changed", None, "MS-W1")]
        gone = c.get("/events", params={"subject": "task"}).json()[-1]
        assert (gone["subject_id"], gone["workflow_id"]) == ("GONE-1", None)
        # numbering continues
        new = make_wf(c, project_id="mao-server")
        assert new["id"] == "MS-W2"
        assert make_task(c, new["id"])["id"] == "MS-3"
        assert c.get("/workflows/MS-W1/tasks").status_code in (404, 405)
        with pytest.raises(AssertionError):
            make_task(c, "MS-W1")  # legacy is read-only
    t = tables(path)
    assert {"v1_tasks", "v1_task_events", "v1_projects", "v1_statuses", "v1_transitions", "v1_task_depends"} <= t
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute("SELECT kind FROM api_tokens WHERE id = 'tok_1'").fetchone()[0] == "agent"
    finally:
        conn.close()
    with TestClient(create_app(path)) as c:  # second start: nothing to do
        assert len(c.get("/workflows", params={"include_legacy": True}).json()) == 3


def test_version_0_is_refused(tmp_path):
    path = v1_db(tmp_path / "old.db", version=0)
    with pytest.raises(RuntimeError, match="previous server release"):
        create_app(path)
    assert "tasks" in tables(path) and "v1_tasks" not in tables(path)


def test_failed_upgrade_leaves_db_as_it_was(tmp_path):
    bad = (
        "INSERT INTO tasks (id, num, status, priority, assignee, goal, context, input_files, constraints,"
        " acceptance_criteria, project_id, version, created_at, updated_at)"
        f" VALUES ('X-1', 9, 'DONE', 'LOW', 'w', 'g', '', '[]', '[]', 'not json', 'inbox', 1, '{TS}', '{TS}');"
    )
    path = v1_db(tmp_path / "old.db", extra=bad)
    with pytest.raises(json.JSONDecodeError):
        create_app(path)
    assert "tasks" in tables(path) and "v1_tasks" not in tables(path) and "workflows" not in tables(path)


def test_new_db_starts_at_version_2(tmp_path):
    path = tmp_path / "new.db"
    create_app(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        conn.close()
