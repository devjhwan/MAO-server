"""Events: listing, tool calls from hooks, retention (docs/design/workflow-model.md 9)."""

from datetime import timedelta

from board.core import clock as server_clock
from board.core import config
from board.core.db import Database
from board.events.service import purge_tool_events
from helpers import CRITERIA, error, make_task, running_wf, transition


def tool(client, wf_id, **extra):
    body = {"workflow_id": wf_id, "session_id": "s-1", "tool": "Bash", "ok": True, **extra}
    return client.post("/events/tool", json=body)


def test_tool_event(client):
    wf = running_wf(client)["id"]
    r = tool(client, wf.lower(), target="pytest -q tests/test_state.py", duration_ms=1200, agent_id="a1",
             transcript_path="C:/t/s.jsonl")
    assert r.status_code == 201
    [ev] = client.get("/events", params={"subject": "tool"}).json()
    assert (ev["workflow_id"], ev["subject_id"], ev["type"]) == (wf, "Bash", "tool_call")
    assert ev["meta"] == {"session_id": "s-1", "agent_id": "a1", "ok": True, "duration_ms": 1200,
                          "transcript_path": "C:/t/s.jsonl", "target": "pytest -q tests/test_state.py"}


def test_tool_target_is_cut(client):
    wf = running_wf(client)["id"]
    tool(client, wf, target="x" * 1000)
    [ev] = client.get("/events", params={"subject": "tool"}).json()
    assert len(ev["meta"]["target"].encode()) <= config.TOOL_TARGET_MAX_BYTES


def test_tool_event_validation(client):
    assert error(tool(client, "INBOX-W9")) == (404, "WORKFLOW_NOT_FOUND")
    wf = running_wf(client)["id"]
    assert error(client.post("/events/tool", json={"workflow_id": wf, "tool": "Bash", "ok": True})) == (422, "VALIDATION_ERROR")
    assert error(client.post("/events/tool", json={"workflow_id": "nope", "session_id": "s", "tool": "x", "ok": True})) == (422, "VALIDATION_ERROR")


def test_workflow_events_and_paging(client):
    wf = running_wf(client)["id"]
    make_task(client, wf)
    tool(client, wf)
    ev = client.get(f"/workflows/{wf}/events").json()
    assert [(e["subject"], e["type"]) for e in ev] == [
        ("workflow", "created"), ("workflow", "state_changed"), ("task", "created"), ("tool", "tool_call")]
    after = client.get(f"/workflows/{wf}/events", params={"after": ev[1]["id"], "limit": 1}).json()
    assert [e["type"] for e in after] == ["created"]
    assert client.get("/events", params={"task_id": "inbox-1"}).json()[0]["subject_id"] == "INBOX-1"


def test_purge_drops_old_tool_events_of_finished_workflows(client, clock, tmp_path):
    keep = running_wf(client)["id"]
    gone = running_wf(client)["id"]
    tool(client, keep)
    tool(client, gone)
    transition(client, gone, "abandon", reason="dropped")
    db: Database = client.app.state.db
    with db.transaction(write=True) as conn:
        assert purge_tool_events(conn) == 0  # just finished
    clock.advance(timedelta(days=config.TOOL_EVENT_RETENTION_DAYS + 1).total_seconds())
    with db.transaction(write=True) as conn:
        assert purge_tool_events(conn) == 1
    left = [e["workflow_id"] for e in client.get("/events", params={"subject": "tool"}).json()]
    assert left == [keep]
    assert any(e["type"] == "state_changed" for e in client.get(f"/workflows/{gone}/events").json())
    assert server_clock and CRITERIA
