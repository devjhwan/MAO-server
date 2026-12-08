"""Startup cleanup of a DB left by the server that still had the start approval."""

from fastapi.testclient import TestClient

from board.core.db import Database
from board.main import create_app
from helpers import CRITERIA, get_wf, make_wf, running_wf, transition

TS = "2026-01-01T00:00:00Z"


def _old_rows(path, waiting, held, abandoned, running):
    """Write what the old server stored: awaiting_approval and interpretation requests."""
    with Database(path).transaction(write=True) as conn:
        conn.execute("UPDATE workflows SET state = 'awaiting_approval' WHERE id = ?", (waiting,))
        for wf_id, to in ((held, "on_hold"), (abandoned, "abandoned")):
            conn.execute("UPDATE workflows SET state = ?, held_from = 'awaiting_approval', hold_reason = 'later'"
                         " WHERE id = ?", (to, wf_id))
        for wf_id, req_state in ((waiting, "open"), (held, "open"), (abandoned, "withdrawn"), (running, "approved")):
            conn.execute("INSERT INTO requests (workflow_id, kind, blocking, state, payload, created_at)"
                         " VALUES (?, 'interpretation', 1, ?, '{}', ?)", (wf_id, req_state, TS))


def _requests(client, **params):
    return [(r["workflow_id"], r["state"]) for r in client.get("/requests", params=params).json()]


def test_startup_turns_old_approval_rows_into_draft_and_withdrawn(tmp_path):
    path = tmp_path / "old.db"
    with TestClient(create_app(path)) as client:
        waiting, held, abandoned = (make_wf(client, criteria=CRITERIA)["id"] for _ in range(3))
        running = running_wf(client)["id"]
    _old_rows(path, waiting, held, abandoned, running)

    with TestClient(create_app(path)) as client:
        assert client.get("/workflows").status_code == 200
        w = get_wf(client, waiting)
        assert (w["state"], w["open_requests"]) == ("draft", [])
        h = get_wf(client, held)
        assert (h["state"], h["held_from"], h["hold_reason"], h["open_requests"]) == ("on_hold", "draft", "later", [])
        a = get_wf(client, abandoned)
        assert (a["state"], a["held_from"]) == ("abandoned", "draft")
        assert get_wf(client, running)["state"] == "in_progress"
        assert _requests(client, state="open") == []
        assert _requests(client) == [(waiting, "withdrawn"), (held, "withdrawn"), (abandoned, "withdrawn"),
                                     (running, "approved")]  # decided ones stay as history
        events = client.get("/events", params={"workflow_id": waiting}).json()
        assert [(e["subject"], e["type"], e["actor"]) for e in events[-2:]] == [
            ("workflow", "state_changed", "system"), ("request", "resolved", "system")]
        before = client.get("/events", params={"limit": 500}).json()

    with TestClient(create_app(path)) as client:  # a second start changes nothing
        assert client.get("/events", params={"limit": 500}).json() == before
        assert transition(client, held, "resume").json()["state"] == "draft"
        assert transition(client, waiting, "start").json()["state"] == "in_progress"
