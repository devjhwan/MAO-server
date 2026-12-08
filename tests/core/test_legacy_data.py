"""A DB upgraded from the task board keeps its legacy workflow and old task IDs readable."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from board.main import create_app
from helpers import error, make_task, make_wf

TS = "2026-01-01T00:00:00Z"
LEGACY = {"status": "DONE", "priority": "HIGH", "assignee": "coder", "reviewer": "reviewer", "context": "ctx 1",
          "acceptance_criteria": ["pytest passes"], "review_notes": "", "review_rejected_count": 1, "depends": []}


@pytest.fixture
def upgraded(tmp_path):
    """The rows the v1 -> v2 upgrade left behind, next to its renamed `v1_` tables."""
    path = tmp_path / "upgraded.db"
    create_app(path)
    conn = sqlite3.connect(path)
    conn.executescript(f"""
    CREATE TABLE v1_tasks (id TEXT PRIMARY KEY, goal TEXT NOT NULL);
    INSERT INTO v1_tasks VALUES ('MS-1', 'board works');
    INSERT INTO projects (id, key, name, version, created_at, updated_at)
    VALUES ('mao-server', 'MS', 'MAO Server', 3, '{TS}', '{TS}');
    INSERT INTO workflows (id, num, project_id, title, goal, state, small, legacy, version, created_at, updated_at, done_at)
    VALUES ('MS-W1', 1, 'mao-server', 'Legacy tasks', 'old', 'done', 0, 1, 1, '{TS}', '{TS}', '{TS}');
    INSERT INTO tasks (id, num, project_id, workflow_id, position, title, state, planned, legacy, version, created_at, updated_at)
    VALUES ('MS-1', 1, 'mao-server', 'MS-W1', 1.0, 'board works', 'done', 1, '{json.dumps(LEGACY)}', 4, '{TS}', '{TS}');
    INSERT INTO events (id, project_id, workflow_id, subject, subject_id, type, actor, token, version, at)
    VALUES (7, 'mao-server', 'MS-W1', 'task', 'MS-1', 'created', 'orchestrator', 'team-a', 1, '{TS}');
    INSERT INTO task_aliases (old_id, new_id) VALUES ('TK-0001', 'MS-1');
    UPDATE counters SET value = 1 WHERE name IN ('task', 'workflow');
    INSERT INTO counters (name, value) VALUES ('key:MS', 1), ('wf:MS', 1);
    """)
    conn.close()
    return path


def test_legacy_workflow_and_old_task_ids_are_readable(upgraded):
    with TestClient(create_app(upgraded)) as c:
        assert c.get("/workflows").json() == []  # legacy hidden by default
        listed = c.get("/workflows", params={"include_legacy": True}).json()
        assert [(w["id"], w["state"], w["legacy"]) for w in listed] == [("MS-W1", "done", True)]
        wf = c.get("/workflows/MS-W1").json()
        assert [(t["id"], t["former_ids"], t["legacy"]) for t in wf["tasks"]] == [("MS-1", ["TK-0001"], LEGACY)]
        assert c.get("/tasks/tk-0001").json()["id"] == "MS-1"
        for url in ("/tasks/TK-0001/history", "/events?task_id=tk-0001"):
            assert [(e["id"], e["token"], e["workflow_id"]) for e in c.get(url).json()] == [(7, "team-a", "MS-W1")]


def test_legacy_workflow_stays_read_only_and_numbering_continues(upgraded):
    with TestClient(create_app(upgraded)) as c:
        r = c.post("/workflows/MS-W1/tasks", json={"title": "more"})
        assert error(r) == (409, "LEGACY_WORKFLOW")
        new = make_wf(c, project_id="mao-server")
        assert new["id"] == "MS-W2"
        assert make_task(c, new["id"])["id"] == "MS-2"
