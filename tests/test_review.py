"""Review stage: IN_PROGRESS -> REVIEW -> DONE / back to TODO."""

from datetime import datetime, timedelta, timezone

import pytest

from app import service


def make(client, **fields):
    body = {"goal": "do something", "assignee": "coder", **fields}
    r = client.post("/tasks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def status(client, task_id, to, **extra):
    return client.post(f"/tasks/{task_id}/status", json={"to": to, **extra})


def claim(client, assignee, **extra):
    return client.post("/tasks/claim-next", json={"assignee": assignee, **extra})


def get(client, task_id):
    return client.get(f"/tasks/{task_id}").json()


def history(client, task_id):
    return client.get(f"/tasks/{task_id}/history").json()


def to_review(client, task_id="TK-0001", artifacts=None):
    t = claim(client, "coder").json()
    assert t["id"] == task_id
    r = status(client, task_id, "DONE", lease_id=t["lease_id"], artifacts=artifacts or ["/out/branch"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "REVIEW"
    return r.json()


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


# ---------- fields ----------

def test_reviewer_defaults_to_none(client):
    t = make(client)
    assert t["reviewer"] is None
    assert t["review_notes"] == ""


def test_reviewer_set_on_create_and_patch(client):
    assert make(client, reviewer="reviewer")["reviewer"] == "reviewer"
    make(client)
    r = client.patch("/tasks/TK-0002", json={"reviewer": "qa"})
    assert r.json()["reviewer"] == "qa"
    r = client.patch("/tasks/TK-0002", json={"reviewer": None})
    assert r.status_code == 200
    assert r.json()["reviewer"] is None


def test_list_filter_by_reviewer(client):
    make(client, reviewer="reviewer")
    make(client)
    assert [t["id"] for t in client.get("/tasks?reviewer=reviewer").json()] == ["TK-0001"]


def test_board_has_review_column(client):
    make(client, reviewer="reviewer")
    to_review(client)
    board = client.get("/board").json()
    assert list(board) == ["WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE"]
    assert [t["id"] for t in board["REVIEW"]] == ["TK-0001"]


# ---------- complete routes to REVIEW ----------

def test_complete_without_reviewer_goes_to_done(client):
    make(client)
    t = claim(client, "coder").json()
    assert status(client, "TK-0001", "DONE", lease_id=t["lease_id"]).json()["status"] == "DONE"


def test_complete_with_reviewer_goes_to_review(client):
    make(client, reviewer="reviewer")
    t = to_review(client, artifacts=["/out/a"])
    assert t["lease_id"] is None
    assert t["artifacts"] == ["/out/a"]
    ev = history(client, "TK-0001")[-1]
    assert ev["type"] == "status_changed"
    assert ev["changes"]["status"] == ["IN_PROGRESS", "REVIEW"]
    assert ev["meta"] == {"reviewer": "reviewer"}


def test_cannot_enter_review_directly(client):
    make(client, reviewer="reviewer")
    claim(client, "coder")
    r = status(client, "TK-0001", "REVIEW")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "INVALID_TRANSITION"


def test_dependents_wait_until_review_approved(client):
    make(client, reviewer="reviewer")
    make(client, goal="next", depends=["TK-0001"])
    to_review(client)
    assert get(client, "TK-0002")["status"] == "WAITING"
    rv = claim(client, "reviewer").json()
    status(client, "TK-0001", "DONE", lease_id=rv["lease_id"])
    assert get(client, "TK-0002")["status"] == "TODO"


# ---------- claiming reviews ----------

def test_reviewer_claims_review_with_lease_and_status_stays(client):
    make(client, reviewer="reviewer")
    to_review(client)
    r = claim(client, "reviewer")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["id"] == "TK-0001"
    assert t["status"] == "REVIEW"
    assert t["assignee"] == "coder"  # unchanged
    assert t["lease_id"]
    ev = history(client, "TK-0001")[-1]
    assert ev["type"] == "claimed"
    assert ev["actor"] == "reviewer"
    assert ev["meta"]["stage"] == "review"
    assert ev["meta"]["lease_id"] == t["lease_id"]


def test_claimed_review_not_given_twice(client):
    make(client, reviewer="reviewer")
    to_review(client)
    assert claim(client, "reviewer").status_code == 200
    assert claim(client, "reviewer").status_code == 204


def test_review_claim_only_for_matching_reviewer(client):
    make(client, reviewer="reviewer")
    to_review(client)
    assert claim(client, "qa").status_code == 204
    assert claim(client, "coder").status_code == 204  # assignee doesn't get its own review


def test_claim_mixes_todo_and_review_by_priority(client):
    make(client, assignee="reviewer", priority="LOW")  # TK-0001, a normal task for "reviewer"
    make(client, reviewer="reviewer", priority="HIGH")  # TK-0002
    to_review(client, "TK-0002")
    assert claim(client, "reviewer").json()["id"] == "TK-0002"
    assert claim(client, "reviewer").json()["id"] == "TK-0001"


def test_review_heartbeat(client, clock):
    make(client, reviewer="reviewer")
    to_review(client)
    t = claim(client, "reviewer", lease_seconds=30).json()
    clock.advance(20)
    r = client.post("/tasks/TK-0001/heartbeat", json={"lease_id": t["lease_id"], "lease_seconds": 30})
    assert r.status_code == 200, r.text
    clock.advance(20)
    make(client)  # write triggers expiry check
    assert get(client, "TK-0001")["lease_id"] == t["lease_id"]


def test_expired_review_lease_requeues_review(client, clock):
    make(client, reviewer="reviewer")
    to_review(client)
    first = claim(client, "reviewer", lease_seconds=10).json()
    clock.advance(11)
    second = claim(client, "reviewer").json()  # claim runs the expiry check first
    assert second["id"] == "TK-0001"
    assert second["status"] == "REVIEW"
    assert second["lease_id"] != first["lease_id"]
    assert second["lease_expired_count"] == 1
    ev = [e for e in history(client, "TK-0001") if e["type"] == "lease_expired"][-1]
    assert "status" not in ev["changes"]

    r = status(client, "TK-0001", "DONE", lease_id=first["lease_id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEASE_LOST"


# ---------- verdicts ----------

def test_approve_moves_to_done_and_clears_notes(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes="fix x")
    to_review(client)
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "DONE", lease_id=rv["lease_id"])
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == "DONE"
    assert t["review_notes"] == ""
    assert t["lease_id"] is None
    assert t["artifacts"] == ["/out/branch"]  # approve without artifacts keeps the coder's


def test_reject_returns_to_assignee_with_notes(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes="api.py:3: no test")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == "TODO"
    assert t["assignee"] == "coder"
    assert t["review_notes"] == "api.py:3: no test"
    assert t["lease_id"] is None
    ev = history(client, "TK-0001")[-1]
    assert ev["changes"]["review_notes"] == ["", "api.py:3: no test"]

    again = claim(client, "coder").json()
    assert again["id"] == "TK-0001"
    assert again["review_notes"] == "api.py:3: no test"


def test_reject_requires_notes(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "REVIEW_NOTES_REQUIRED"
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes="   ")
    assert r.status_code == 422
    assert get(client, "TK-0001")["status"] == "REVIEW"


def test_review_notes_rejected_outside_reject(client):
    make(client)
    t = claim(client, "coder").json()
    r = status(client, "TK-0001", "DONE", lease_id=t["lease_id"], review_notes="hi")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "REVIEW_NOTES_NOT_ALLOWED"


def test_review_notes_length_limit(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes="x" * 601)
    assert r.status_code == 422


def test_reject_with_pending_dependency_goes_waiting(client):
    make(client, reviewer="reviewer")  # TK-0001
    make(client, goal="dep")  # TK-0002
    to_review(client)
    # A dependency added while in review doesn't move the REVIEW task...
    r = client.patch("/tasks/TK-0001", json={"depends": ["TK-0002"]})
    assert r.json()["status"] == "REVIEW"
    # ...but a rejection sends it to WAITING until the dependency is done.
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes="needs dep")
    assert r.json()["status"] == "WAITING"


def test_release_review_keeps_it_queued(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "REVIEW", lease_id=rv["lease_id"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "REVIEW"
    assert r.json()["lease_id"] is None
    assert claim(client, "reviewer").json()["id"] == "TK-0001"


def test_orchestrator_can_approve_without_lease(client):
    make(client, reviewer="reviewer")
    to_review(client)
    assert status(client, "TK-0001", "DONE").json()["status"] == "DONE"


def test_review_task_untouched_by_dependency_reopen(client):
    make(client, goal="dep")  # TK-0001
    make(client, reviewer="reviewer", depends=["TK-0001"])  # TK-0002
    t = claim(client, "coder").json()
    status(client, "TK-0001", "DONE", lease_id=t["lease_id"])
    to_review(client, "TK-0002")
    status(client, "TK-0001", "TODO")  # reopen the dependency
    assert get(client, "TK-0002")["status"] == "REVIEW"


def test_cannot_add_blocker_to_review_task(client):
    make(client, reviewer="reviewer")
    to_review(client)
    r = client.post("/tasks", json={"goal": "x", "assignee": "coder", "dependents": ["TK-0001"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DEPENDENT_IN_REVIEW"
    assert client.get("/tasks").json()[-1]["id"] == "TK-0001"  # nothing created


# ---------- rejection count ----------

def reject(client, notes="fix it"):
    rv = claim(client, "reviewer").json()
    r = status(client, "TK-0001", "TODO", lease_id=rv["lease_id"], review_notes=notes)
    assert r.status_code == 200, r.text
    return r.json()


def test_rejected_count_starts_at_zero(client):
    assert make(client, reviewer="reviewer")["review_rejected_count"] == 0


def test_rejected_count_increments_per_rejection_and_is_never_reset(client):
    make(client, reviewer="reviewer")
    to_review(client)
    assert reject(client)["review_rejected_count"] == 1
    to_review(client)
    assert reject(client)["review_rejected_count"] == 2
    ev = history(client, "TK-0001")[-1]
    assert ev["changes"]["review_rejected_count"] == [1, 2]

    to_review(client)
    rv = claim(client, "reviewer").json()
    done = status(client, "TK-0001", "DONE", lease_id=rv["lease_id"]).json()
    assert done["review_rejected_count"] == 2  # approval keeps it
    assert status(client, "TK-0001", "TODO").json()["review_rejected_count"] == 2  # reopen too


def test_release_review_does_not_count(client):
    make(client, reviewer="reviewer")
    to_review(client)
    rv = claim(client, "reviewer").json()
    assert status(client, "TK-0001", "REVIEW", lease_id=rv["lease_id"]).json()["review_rejected_count"] == 0


# ---------- rejection circuit breaker ----------

from app import config  # noqa: E402


def cycle_reject(client, notes="fix it"):
    to_review(client)
    return reject(client, notes)


def test_breaker_not_tripped_before_limit(client):
    make(client, reviewer="reviewer")
    for _ in range(config.REVIEW_MAX_REJECTIONS - 1):
        assert cycle_reject(client)["status"] == "TODO"
    assert len(client.get("/tasks").json()) == 1


def test_breaker_creates_escalation_and_pauses_task(client):
    make(client, reviewer="reviewer")
    for i in range(3):
        t = cycle_reject(client, notes=f"api.py:{i}: still wrong")
    assert t["status"] == "WAITING"
    assert t["review_rejected_count"] == 3
    assert t["depends"] == ["TK-0002"]

    esc = get(client, "TK-0002")
    assert esc["assignee"] == "human"
    assert esc["status"] == "TODO"
    assert esc["goal"] == "Resolve repeated review rejection of TK-0001"
    assert esc["dependents"] == ["TK-0001"]
    assert "rejected 3 times" in esc["context"]
    assert esc["context"].endswith("api.py:2: still wrong")
    assert esc["reviewer"] is None
    assert history(client, "TK-0002")[0]["actor"] == "system"

    reject_ev = [e for e in history(client, "TK-0001") if e["type"] == "status_changed"][-1]
    assert reject_ev["meta"]["escalated"] is True
    assert reject_ev["meta"]["rejections"] == 3


def test_resolving_escalation_resumes_task_and_next_trip_at_double(client):
    make(client, reviewer="reviewer")
    for _ in range(3):
        cycle_reject(client)
    status(client, "TK-0002", "IN_PROGRESS")
    status(client, "TK-0002", "DONE")
    assert get(client, "TK-0001")["status"] == "TODO"

    for _ in range(2):  # rejections 4 and 5: no new escalation
        assert cycle_reject(client)["status"] == "TODO"
    t = cycle_reject(client)  # 6th
    assert t["status"] == "WAITING"
    assert t["depends"] == ["TK-0002", "TK-0003"]
    assert get(client, "TK-0003")["goal"] == "Resolve repeated review rejection of TK-0001"


def test_escalation_inherits_priority(client):
    make(client, reviewer="reviewer", priority="CRITICAL")
    for _ in range(3):
        cycle_reject(client)
    assert get(client, "TK-0002")["effective_priority"] == "CRITICAL"


def test_breaker_disabled_with_zero(client, monkeypatch):
    monkeypatch.setattr(config, "REVIEW_MAX_REJECTIONS", 0)
    make(client, reviewer="reviewer")
    for _ in range(4):
        assert cycle_reject(client)["status"] == "TODO"
    assert len(client.get("/tasks").json()) == 1


def test_breaker_custom_limit_and_assignee(client, monkeypatch):
    monkeypatch.setattr(config, "REVIEW_MAX_REJECTIONS", 1)
    monkeypatch.setattr(config, "ESCALATION_ASSIGNEE", "orchestrator")
    make(client, reviewer="reviewer")
    assert cycle_reject(client)["status"] == "WAITING"
    assert get(client, "TK-0002")["assignee"] == "orchestrator"


def test_escalation_context_truncated_to_limit(client, monkeypatch):
    monkeypatch.setattr(config, "REVIEW_MAX_REJECTIONS", 1)
    make(client, reviewer="reviewer")
    cycle_reject(client, notes="한" * 200)  # 600 bytes of 3-byte chars
    ctx = get(client, "TK-0002")["context"]
    assert len(ctx.encode("utf-8")) <= config.CONTEXT_MAX_BYTES
    assert ctx.endswith("...")
    assert "�" not in ctx  # never cut inside a character


# ---------- resubmit (TODO -> REVIEW) ----------

def test_resubmit_after_escalation_then_approve_without_worker(client):
    make(client, reviewer="reviewer")
    for _ in range(3):
        cycle_reject(client, notes="rename to minus")
    status(client, "TK-0002", "IN_PROGRESS")
    status(client, "TK-0002", "DONE")
    assert get(client, "TK-0001")["status"] == "TODO"

    r = status(client, "TK-0001", "REVIEW")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == "REVIEW"
    assert t["review_notes"] == ""  # stale rejection cleared
    assert t["review_rejected_count"] == 3
    assert t["artifacts"] == ["/out/branch"]
    assert t["lease_id"] is None  # queued for a reviewer
    ev = history(client, "TK-0001")[-1]
    assert ev["meta"] == {"resubmitted": True, "reviewer": "reviewer"}
    assert ev["changes"]["review_notes"] == ["rename to minus", ""]

    assert status(client, "TK-0001", "DONE").json()["status"] == "DONE"


def test_resubmitted_task_is_claimable_by_reviewer(client):
    make(client, reviewer="reviewer")
    cycle_reject(client)
    status(client, "TK-0001", "REVIEW")
    t = claim(client, "reviewer").json()
    assert t["id"] == "TK-0001" and t["status"] == "REVIEW" and t["lease_id"]
    assert claim(client, "coder").status_code == 204


def test_resubmit_needs_reviewer_and_artifacts(client):
    make(client)  # no reviewer
    r = status(client, "TK-0001", "REVIEW")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_REVIEWER"
    make(client, reviewer="reviewer")  # never worked on: no artifacts
    r = status(client, "TK-0002", "REVIEW")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOTHING_TO_REVIEW"
    assert get(client, "TK-0002")["status"] == "TODO"


def test_resubmit_only_from_todo(client):
    make(client, reviewer="reviewer")
    to_review(client)
    status(client, "TK-0001", "DONE")
    r = status(client, "TK-0001", "REVIEW")  # DONE -> REVIEW is not a resubmit
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_TRANSITION"


def test_resubmit_rejects_review_notes(client):
    make(client, reviewer="reviewer")
    cycle_reject(client)
    r = status(client, "TK-0001", "REVIEW", review_notes="x")
    assert r.status_code == 422 and r.json()["error"]["code"] == "REVIEW_NOTES_NOT_ALLOWED"
