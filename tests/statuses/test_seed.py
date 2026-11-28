"""Statuses/transitions tables seeded from the defaults file at startup (docs/design/statuses.md 5.7, 5.8)."""

import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from board.core import config
from board.core.db import Database
from board.core.errors import ApiError
from board.main import create_app
from board.statuses.models import Kind
from board.statuses.service import StatusSet, seed_statuses
from helpers import make

STATUSES = [  # id, kind, position, default (5.8)
    ("WAITING", "waiting", 10, 1),
    ("TODO", "ready", 20, 1),
    ("IN_PROGRESS", "active", 30, 1),
    ("REVIEW", "review", 40, 1),
    ("PAUSED", "paused", 50, 1),
    ("DONE", "done", 60, 1),
]
TRANSITIONS = {  # id: (from, to, rules)
    "start": ("TODO", "IN_PROGRESS", []),
    "complete": ("IN_PROGRESS", "DONE", ["review_gate"]),
    "release": ("IN_PROGRESS", "TODO", []),
    "release-paused": ("PAUSED", "TODO", []),
    "reopen": ("DONE", "TODO", []),
    "approve": ("REVIEW", "DONE", ["approve"]),
    "reject": ("REVIEW", "TODO", ["reject"]),
    "release-review": ("REVIEW", "REVIEW", []),
    "resubmit": ("TODO", "REVIEW", ["resubmit"]),
}


def rows(db_path, sql, *args):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [tuple(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def execute(db_path, sql, *args):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def statuses(db_path):
    return rows(db_path, "SELECT id, kind, position, is_default FROM statuses ORDER BY position")


def transitions(db_path):
    return {
        r[0]: (r[1], r[2], json.loads(r[3]))
        for r in rows(db_path, "SELECT id, from_status, to_status, rules FROM transitions")
    }


def write_defaults(tmp_path, monkeypatch, edit):
    data = json.loads(config.STATUS_DEFAULTS_PATH.read_text(encoding="utf-8"))
    edit(data)
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(config, "STATUS_DEFAULTS_PATH", path)
    return path


def test_empty_db_gets_default_statuses_and_transitions(tmp_path):
    db = tmp_path / "t.db"
    create_app(db)
    assert statuses(db) == STATUSES
    assert transitions(db) == TRANSITIONS
    labels = rows(db, "SELECT id, label, version FROM statuses")
    assert all(label == sid and version == 1 for sid, label, version in labels)


def test_seeds_once_and_not_again(tmp_path):
    db = tmp_path / "t.db"
    create_app(db)
    execute(db, "UPDATE statuses SET label = 'To do' WHERE id = 'TODO'")
    execute(db, "DELETE FROM transitions")  # user removed them all: stays empty
    create_app(db)
    assert rows(db, "SELECT label FROM statuses WHERE id = 'TODO'") == [("To do",)]
    assert transitions(db) == {}
    assert len(statuses(db)) == 6


def test_existing_db_without_tables_is_seeded_and_keeps_tasks(tmp_path):
    db = tmp_path / "t.db"
    with TestClient(create_app(db)) as c:
        tid = make(c)["id"]
    execute(db, "DROP TABLE transitions")
    execute(db, "DROP TABLE statuses")  # as a DB from before this change
    with TestClient(create_app(db)) as c:
        assert c.get(f"/tasks/{tid}").json()["status"] == "TODO"
    assert statuses(db) == STATUSES
    assert transitions(db) == TRANSITIONS


@pytest.mark.parametrize("edit, reason", [
    pytest.param(lambda d: d["statuses"].pop(3), "no status of kind review", id="missing-kind"),
    pytest.param(lambda d: d["statuses"][1].pop("kind"), "statuses.1.kind: Field required", id="no-kind-field"),
    pytest.param(
        lambda d: d["statuses"].append({"id": "QUEUED", "kind": "ready", "position": 25, "default": True}),
        "kind ready must have exactly one default", id="two-defaults",
    ),
    pytest.param(
        lambda d: d["statuses"].append({"id": "HOLD", "kind": "waiting", "position": 15}),
        "kind waiting must have exactly one status", id="two-waiting",
    ),
    pytest.param(
        lambda d: d["transitions"][0].update(rules=["approve"]),
        "start (rules): RULE_NOT_APPLICABLE", id="bad-rule-kind",
    ),
    pytest.param(
        lambda d: d["transitions"].append({"id": "wait", "from_status": "TODO", "to_status": "WAITING"}),
        "wait (to_status): AUTOMATIC_STATUS", id="into-automatic",
    ),
    pytest.param(
        lambda d: d["transitions"].append({"id": "go", "from_status": "TODO", "to_status": "NOPE"}),
        "go (to_status): UNKNOWN_STATUS", id="unknown-status",
    ),
    pytest.param(
        lambda d: d["transitions"].append({"id": "again", "from_status": "TODO", "to_status": "IN_PROGRESS"}),
        "again: TRANSITION_EXISTS", id="duplicate-pair",
    ),
    pytest.param(lambda d: d["statuses"][0].update(kind="blocked"), "statuses.0.kind", id="unknown-kind"),
    pytest.param(lambda d: d["statuses"][0].update(id="waiting"), "statuses.0.id", id="bad-id"),
])
def test_invalid_defaults_file_fails_startup(tmp_path, monkeypatch, edit, reason):
    path = write_defaults(tmp_path, monkeypatch, edit)
    db = tmp_path / "t.db"
    with pytest.raises(RuntimeError, match=re.escape(f"invalid status defaults {path}")) as exc:
        create_app(db)
    assert reason in str(exc.value)
    assert statuses(db) == []  # nothing half-seeded


def test_too_many_statuses_fails_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATUSES_MAX", 5)
    with pytest.raises(RuntimeError, match="TOO_MANY_STATUSES"):
        create_app(tmp_path / "t.db")


def test_unreadable_defaults_file_fails_startup(tmp_path, monkeypatch):
    path = tmp_path / "missing.json"
    monkeypatch.setattr(config, "STATUS_DEFAULTS_PATH", path)
    with pytest.raises(RuntimeError, match="invalid status defaults .*cannot read"):
        create_app(tmp_path / "t.db")


def test_custom_defaults_file_is_used(tmp_path, monkeypatch):
    def edit(d):
        d["statuses"].append({"id": "TESTING", "kind": "active", "position": 35, "label": "Testing"})
        d["transitions"].append({"id": "test", "from_status": "IN_PROGRESS", "to_status": "TESTING"})
        d["statuses"][0]["default"] = False  # singleton: always stored as default
    write_defaults(tmp_path, monkeypatch, edit)
    db = tmp_path / "t.db"
    create_app(db)
    assert ("TESTING", "active", 35, 0) in statuses(db)
    assert ("WAITING", "waiting", 10, 1) in statuses(db)
    assert transitions(db)["test"] == ("IN_PROGRESS", "TESTING", [])


def test_task_with_unknown_status_fails_startup(tmp_path):
    db = tmp_path / "t.db"
    with TestClient(create_app(db)) as c:
        make(c)
        make(c)
    execute(db, "UPDATE tasks SET status = 'BLOCKED'")
    with pytest.raises(RuntimeError, match=r"tasks use unknown statuses: BLOCKED \(2\)"):
        create_app(db)


def test_status_set_reads_kinds_and_defaults(tmp_path):
    db = Database(tmp_path / "t.db")
    with db.transaction(write=True) as conn:
        assert seed_statuses(conn) is True
        assert seed_statuses(conn) is False
        s = StatusSet.load(conn)
    assert s.kind("REVIEW") is Kind.REVIEW
    assert "NOPE" not in s and "TODO" in s
    assert s.default(Kind.READY) == "TODO"
    assert (s.waiting, s.paused) == ("WAITING", "PAUSED")
    assert s.ids() == ["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]
    assert s.ids(Kind.ACTIVE, Kind.REVIEW) == ["IN_PROGRESS", "REVIEW"]


def test_checks_raise_api_errors(tmp_path):
    from board.statuses.models import StatusCreate, TransitionCreate
    from board.statuses.service import insert_status, insert_transition

    db = Database(tmp_path / "t.db")
    with db.transaction(write=True) as conn:
        seed_statuses(conn)
        s = StatusSet.load(conn)
        cases = [
            (lambda: insert_status(conn, StatusCreate(id="TODO", kind="ready")), 409, "STATUS_EXISTS"),
            (lambda: insert_status(conn, StatusCreate(id="HOLD", kind="paused")), 409, "KIND_IS_SINGLETON"),
            (lambda: insert_transition(conn, TransitionCreate(id="x", from_status="WAITING", to_status="TODO"), s),
             422, "AUTOMATIC_STATUS"),
            (lambda: insert_transition(conn, TransitionCreate(id="y", from_status="PAUSED", to_status="DONE"), s),
             422, "AUTOMATIC_STATUS"),
            (lambda: insert_transition(conn, TransitionCreate(id="start", from_status="DONE", to_status="DONE"), s),
             409, "TRANSITION_EXISTS"),
        ]
        for call, status_code, code in cases:
            with pytest.raises(ApiError) as exc:
                call()
            assert (exc.value.status_code, exc.value.code) == (status_code, code)
        with pytest.raises(ApiError) as exc:
            insert_transition(conn, TransitionCreate(id="z", from_status="BOGUS", to_status="TODO"), s)
        assert exc.value.to_body()["error"] == {
            "code": "UNKNOWN_STATUS", "message": "unknown status 'BOGUS'", "field": "from_status", "status": "BOGUS",
        }
        insert_status(conn, StatusCreate(id="QUEUED", kind="ready"))
        assert conn.execute("SELECT position, label, is_default FROM statuses WHERE id = 'QUEUED'").fetchone()[:] == (70, "QUEUED", 0)
