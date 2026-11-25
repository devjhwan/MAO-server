"""MCP wrapper, worker role: lease ownership, heartbeat, loss handling."""

import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import service
from mao_mcp.config import Settings
from mao_mcp.core import ToolFailure, WorkerCore


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(service, "_utcnow", c)
    return c


@pytest.fixture
def api(server_url):
    with httpx.Client(base_url=server_url, headers={"X-Actor": "test"}) as c:
        yield c


@pytest.fixture
def make_worker(server_url):
    workers = []

    def make(assignee="coder", lease_seconds=300, heartbeat_interval=1000.0, **kw):
        s = Settings(url=server_url, role="worker", assignee=assignee, actor=f"{assignee}-1",
                     lease_seconds=lease_seconds, **kw)
        w = WorkerCore(s, heartbeat_interval=heartbeat_interval)
        workers.append(w)
        return w

    yield make
    for w in workers:
        w.close()


def create(api, **fields):
    r = api.post("/tasks", json={"goal": "do it", "assignee": "coder", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def get(api, task_id):
    return api.get(f"/tasks/{task_id}").json()


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


# ---------- claim / complete ----------

def test_claim_then_complete_with_artifacts(api, make_worker):
    t = create(api, context="ctx", acceptance_criteria=["works"])
    w = make_worker()
    out = w.claim_next()
    assert t["id"] in out and '"goal": "do it"' in out and "works" in out
    assert "lease_id" not in out  # never shown to the LLM
    server = get(api, t["id"])
    assert server["status"] == "IN_PROGRESS" and server["assignee"] == "coder"
    assert w.held_task_id == t["id"]

    out = w.complete(["C:/out/report.md", "https://example.com/pr/1"])
    assert "DONE" in out
    server = get(api, t["id"])
    assert server["status"] == "DONE"
    assert server["artifacts"] == ["C:/out/report.md", "https://example.com/pr/1"]
    assert w.held_task_id is None
    # actor header recorded
    hist = api.get(f"/tasks/{t['id']}/history").json()
    assert hist[-1]["actor"] == "coder-1"


def test_claim_uses_fixed_assignee_and_lease_seconds(api, make_worker, clock):
    create(api, assignee="reviewer")
    t = create(api)
    w = make_worker(lease_seconds=42)
    w.claim_next()
    server = get(api, t["id"])
    assert parse(server["lease_expires_at"]) == clock.now + timedelta(seconds=42)


def test_no_task_available(make_worker):
    w = make_worker()
    assert "No task available" in w.claim_next()
    assert w.current_task() == "No task held."


def test_second_claim_refused_while_holding(api, make_worker):
    t1 = create(api, goal="first")
    t2 = create(api, goal="second")
    w = make_worker()
    w.claim_next()
    out = w.claim_next()
    assert "already hold" in out and t1["id"] in out
    assert get(api, t2["id"])["status"] == "TODO"
    assert w.held_task_id == t1["id"]


def test_current_task_is_fresh(api, make_worker):
    t = create(api)
    w = make_worker()
    w.claim_next()
    api.patch(f"/tasks/{t['id']}", json={"context": "updated by orchestrator"})
    assert "updated by orchestrator" in w.current_task()


def test_complete_and_release_without_task(make_worker):
    w = make_worker()
    with pytest.raises(ToolFailure) as e:
        w.complete([])
    assert e.value.code == "NO_TASK"
    with pytest.raises(ToolFailure):
        w.release("x")


def test_release_returns_task_to_queue(api, make_worker):
    t = create(api)
    w = make_worker()
    w.claim_next()
    out = w.release("missing credentials")
    assert "missing credentials" in out
    assert get(api, t["id"])["status"] == "TODO"
    assert w.held_task_id is None
    # can claim again afterwards (one at a time, not one ever)
    assert t["id"] in w.claim_next()


def test_complete_validation_error_keeps_task(api, make_worker):
    t = create(api)
    w = make_worker()
    w.claim_next()
    with pytest.raises(ToolFailure) as e:
        w.complete(["relative/path.txt"])
    assert e.value.code == "VALIDATION_ERROR"
    assert "ERROR VALIDATION_ERROR" in e.value.text and "artifacts" in e.value.text
    assert w.held_task_id == t["id"]
    assert get(api, t["id"])["status"] == "IN_PROGRESS"


# ---------- heartbeat ----------

def test_heartbeat_keeps_lease_alive_past_original_expiry(api, make_worker, clock):
    t = create(api)
    w = make_worker(lease_seconds=10, heartbeat_interval=0.05)
    w.claim_next()
    start = clock.now
    assert parse(get(api, t["id"])["lease_expires_at"]) == start + timedelta(seconds=10)

    clock.advance(8)
    wait_for(lambda: parse(get(api, t["id"])["lease_expires_at"]) == start + timedelta(seconds=18))
    clock.advance(8)  # 16s > original 10s expiry
    wait_for(lambda: parse(get(api, t["id"])["lease_expires_at"]) == start + timedelta(seconds=26))
    create(api, goal="any write runs the expiry check")
    task = get(api, t["id"])
    assert task["status"] == "IN_PROGRESS" and task["lease_expired_count"] == 0
    assert not w.lease_lost
    w.complete([])
    assert get(api, t["id"])["status"] == "DONE"


def test_heartbeat_thread_stops_after_complete(api, make_worker):
    create(api)
    w = make_worker(heartbeat_interval=0.05)
    w.claim_next()
    thread = w._hb_thread
    assert thread.is_alive()
    w.complete([])
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_transient_heartbeat_error_keeps_lease(api, make_worker, monkeypatch):
    t = create(api)
    w = make_worker()
    w.claim_next()

    def boom(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(w._hb_client._http, "request", boom)
    assert w.heartbeat_once() is True  # retry next tick
    assert w.held_task_id == t["id"] and not w.lease_lost
    monkeypatch.undo()
    assert w.heartbeat_once() is True


# ---------- lease lost ----------

def _assert_reclaimed(e, task_id):
    assert e.value.code == "LEASE_LOST"
    assert f"Task {task_id} was reclaimed (lease lost)" in e.value.text
    assert "do not complete it" in e.value.text


def test_lease_lost_via_heartbeat_blocks_all_calls(api, make_worker, clock):
    t = create(api)
    create(api, goal="another")
    w = make_worker(lease_seconds=10)
    w.claim_next()
    clock.advance(11)  # missed heartbeats; server reclaims on the next write
    assert w.heartbeat_once() is False
    assert w.lease_lost and w.held_task_id is None
    assert get(api, t["id"])["status"] == "TODO"

    for call in (w.current_task, w.claim_next, lambda: w.complete([]), lambda: w.release("r"),
                 lambda: w.add_blocker("b", "spec")):
        with pytest.raises(ToolFailure) as e:
            call()
        _assert_reclaimed(e, t["id"])
    assert get(api, t["id"])["status"] == "TODO"  # wrapper did not touch it


def test_lease_lost_detected_by_heartbeat_thread(api, make_worker):
    t = create(api)
    w = make_worker(heartbeat_interval=0.05)
    w.claim_next()
    # orchestrator releases it (no lease_id) -> lease gone
    assert api.post(f"/tasks/{t['id']}/status", json={"to": "TODO"}).status_code == 200
    wait_for(lambda: w.lease_lost)
    with pytest.raises(ToolFailure) as e:
        w.current_task()
    _assert_reclaimed(e, t["id"])


def test_lease_lost_returned_by_complete(api, make_worker, clock):
    t = create(api)
    w = make_worker(lease_seconds=10)
    w.claim_next()
    clock.advance(11)
    # another instance of the same role takes it over
    other = make_worker()
    assert t["id"] in other.claim_next()
    with pytest.raises(ToolFailure) as e:
        w.complete(["C:/out/x"])
    _assert_reclaimed(e, t["id"])
    assert get(api, t["id"])["status"] == "IN_PROGRESS"
    assert get(api, t["id"])["artifacts"] == []
    with pytest.raises(ToolFailure):
        w.claim_next()


def test_lease_lost_returned_by_release(api, make_worker, clock):
    t = create(api)
    w = make_worker(lease_seconds=10)
    w.claim_next()
    clock.advance(11)
    with pytest.raises(ToolFailure) as e:
        w.release("giving up")
    _assert_reclaimed(e, t["id"])


def test_current_task_detects_deleted_task(api, make_worker):
    t = create(api)
    w = make_worker()
    w.claim_next()
    api.post(f"/tasks/{t['id']}/status", json={"to": "TODO"})
    api.delete(f"/tasks/{t['id']}")
    with pytest.raises(ToolFailure) as e:
        w.current_task()
    _assert_reclaimed(e, t["id"])


# ---------- add_blocker ----------

def test_add_blocker_pauses_held_task_and_clears_state(api, make_worker):
    t = create(api, priority="HIGH")
    w = make_worker(heartbeat_interval=0.05)
    w.claim_next()
    thread = w._hb_thread
    out = w.add_blocker("define API spec", "spec-writer", context="need schema",
                        acceptance_criteria=["spec doc exists"])
    blocker_id = out.split("Created blocker ")[1].split(" ")[0]
    assert f"paused until {blocker_id} is done; stop working on it" in out
    assert w.held_task_id is None and not w.lease_lost
    thread.join(timeout=2)
    assert not thread.is_alive()

    held = get(api, t["id"])
    assert held["status"] == "PAUSED" and held["lease_id"] is None
    assert held["depends"] == [blocker_id]
    blocker = get(api, blocker_id)
    assert blocker["assignee"] == "spec-writer"
    assert blocker["effective_priority"] == "HIGH"
    assert blocker["acceptance_criteria"] == ["spec doc exists"]

    # the worker is free: no task -> nothing claimable (paused task waits)
    assert "No task available" in w.claim_next()
    # once the blocker is done, the paused task comes back to the queue
    api.post(f"/tasks/{blocker_id}/status", json={"to": "IN_PROGRESS"})
    api.post(f"/tasks/{blocker_id}/status", json={"to": "DONE"})
    assert t["id"] in w.claim_next()


def test_add_blocker_validation_error_keeps_task(api, make_worker):
    t = create(api)
    w = make_worker()
    w.claim_next()
    with pytest.raises(ToolFailure) as e:
        w.add_blocker("x" * 200, "spec")
    assert e.value.code == "VALIDATION_ERROR" and "goal" in e.value.text
    assert w.held_task_id == t["id"]
    assert get(api, t["id"])["status"] == "IN_PROGRESS"


def test_add_blocker_requires_held_task(make_worker):
    w = make_worker()
    with pytest.raises(ToolFailure) as e:
        w.add_blocker("b", "spec")
    assert e.value.code == "NO_TASK"


# ---------- dependency results ----------

def task_json(text):
    """Worker tool output is a header line followed by the task JSON."""
    import json
    return json.loads(text[text.index("{"):])


def done_with_artifacts(api, task_id, artifacts):
    assert api.post(f"/tasks/{task_id}/status", json={"to": "IN_PROGRESS"}).status_code == 200
    r = api.post(f"/tasks/{task_id}/status", json={"to": "DONE", "artifacts": artifacts})
    assert r.status_code == 200, r.text


def test_claim_shows_dependency_artifacts(api, make_worker):
    branch = "git+file:///C:/work/app#worker/coder-1"
    create(api, goal="login api works")  # TK-0001 (coder)
    create(api, goal="review login api", assignee="reviewer", depends=["TK-0001"])  # TK-0002, WAITING
    done_with_artifacts(api, "TK-0001", [branch, "C:/work/app/api/login.py"])

    view = task_json(make_worker("reviewer").claim_next())
    assert view["id"] == "TK-0002"
    assert view["depends_results"] == [{
        "id": "TK-0001", "status": "DONE", "assignee": "coder",
        "goal": "login api works", "artifacts": [branch, "C:/work/app/api/login.py"],
    }]


def test_dependency_results_follow_depends_order(api, make_worker):
    create(api, goal="first")  # TK-0001
    create(api, goal="fix")  # TK-0002
    create(api, goal="review", assignee="reviewer", depends=["TK-0001", "TK-0002"])
    done_with_artifacts(api, "TK-0001", ["/out/a"])
    done_with_artifacts(api, "TK-0002", ["/out/b"])

    w = make_worker("reviewer")
    view = task_json(w.claim_next())
    assert [d["id"] for d in view["depends_results"]] == ["TK-0001", "TK-0002"]
    assert task_json(w.current_task())["depends_results"] == view["depends_results"]


def test_no_depends_means_no_dependency_results(api, make_worker):
    create(api)
    assert "depends_results" not in task_json(make_worker().claim_next())


def test_dependency_lookup_failure_marks_entry_only(api, make_worker, monkeypatch):
    from mao_mcp.client import MaoError

    create(api)  # TK-0001
    create(api, depends=["TK-0001"])  # TK-0002
    done_with_artifacts(api, "TK-0001", [])
    w = make_worker()
    real_get = w._client.get_task

    def flaky_get(task_id):
        if task_id == "TK-0001":
            raise MaoError("UNREACHABLE", "boom")
        return real_get(task_id)

    monkeypatch.setattr(w._client, "get_task", flaky_get)
    view = task_json(w.claim_next())
    assert view["id"] == "TK-0002"
    assert view["depends_results"] == [{"id": "TK-0001", "error": "UNREACHABLE"}]
    assert w.held_task_id == "TK-0002"


# ---------- review stage ----------

def coder_to_review(api, make_worker, artifacts=("/out/branch",)):
    create(api, reviewer="reviewer")
    coder = make_worker("coder")
    coder.claim_next()
    out = coder.complete(list(artifacts))
    return coder, out


def test_coder_complete_goes_to_review(api, make_worker):
    coder, out = coder_to_review(api, make_worker)
    assert "is in REVIEW for 'reviewer'" in out
    assert coder.held_task_id is None
    assert get(api, "TK-0001")["status"] == "REVIEW"


def test_reviewer_claims_and_approves(api, make_worker):
    coder_to_review(api, make_worker, artifacts=["/out/branch", "/out/file.py"])
    rv = make_worker("reviewer")
    out = rv.claim_next()
    assert out.startswith("Claimed TK-0001 for REVIEW")
    view = task_json(out)
    assert view["status"] == "REVIEW"
    assert view["artifacts"] == ["/out/branch", "/out/file.py"]
    assert "lease_id" not in out

    assert "Approved TK-0001" in rv.complete()
    t = get(api, "TK-0001")
    assert t["status"] == "DONE"
    assert t["artifacts"] == ["/out/branch", "/out/file.py"]  # approval keeps them
    assert rv.held_task_id is None


def test_request_changes_then_coder_sees_notes(api, make_worker):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer")
    rv.claim_next()
    out = rv.request_changes("api.py:3: missing test -> add one")
    assert "back with 'coder'" in out
    assert rv.held_task_id is None
    t = get(api, "TK-0001")
    assert t["status"] == "TODO"
    assert t["review_notes"] == "api.py:3: missing test -> add one"

    view = task_json(make_worker("coder").claim_next())
    assert view["review_notes"] == "api.py:3: missing test -> add one"


def test_review_notes_hidden_when_empty(api, make_worker):
    create(api)
    assert "review_notes" not in task_json(make_worker().claim_next())


def test_request_changes_only_while_reviewing(api, make_worker):
    create(api)
    w = make_worker()
    w.claim_next()
    with pytest.raises(ToolFailure) as e:
        w.request_changes("x")
    assert e.value.code == "NOT_REVIEWING"
    assert w.held_task_id == "TK-0001"


def test_request_changes_requires_notes(api, make_worker):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer")
    rv.claim_next()
    with pytest.raises(ToolFailure) as e:
        rv.request_changes("   ")
    assert e.value.code == "VALIDATION_ERROR"
    assert rv.held_task_id == "TK-0001"  # still holding the review


def test_release_review_keeps_it_queued(api, make_worker):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer")
    rv.claim_next()
    out = rv.release("not my area")
    assert "now REVIEW" in out
    assert get(api, "TK-0001")["lease_id"] is None
    assert make_worker("reviewer").claim_next().startswith("Claimed TK-0001 for REVIEW")


def test_add_blocker_refused_during_review(api, make_worker):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer")
    rv.claim_next()
    with pytest.raises(ToolFailure) as e:
        rv.add_blocker("x", "coder")
    assert e.value.code == "IN_REVIEW"
    assert rv.held_task_id == "TK-0001"
    assert len(api.get("/tasks").json()) == 1


def test_review_lease_heartbeat_and_loss(api, make_worker, clock):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer", lease_seconds=30)
    rv.claim_next()
    clock.advance(20)
    assert rv.heartbeat_once() is True
    clock.advance(20)
    assert "REVIEW" in rv.current_task()  # still held thanks to the heartbeat

    clock.advance(31)
    api.post("/tasks", json={"goal": "x", "assignee": "other"})  # write runs expiry
    with pytest.raises(ToolFailure) as e:
        rv.current_task()
    assert e.value.code == "LEASE_LOST"


def test_rejected_count_shown_to_coder_after_rejection(api, make_worker):
    coder_to_review(api, make_worker)
    first_view = task_json(make_worker("reviewer").claim_next())
    assert "review_rejected_count" not in first_view  # hidden while zero


def test_rejected_count_visible_after_request_changes(api, make_worker):
    coder_to_review(api, make_worker)
    rv = make_worker("reviewer")
    rv.claim_next()
    rv.request_changes("x.py:1: bug -> fix")
    view = task_json(make_worker("coder").claim_next())
    assert view["review_rejected_count"] == 1
