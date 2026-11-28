"""Status changes, claims, leases and review rules follow the transitions table
and status kinds (docs/design/statuses.md 5.4, K2-K6, K10-K13)."""

from datetime import timedelta

from helpers import claim, error, get, history, make, parse, status


def add_status(client, status_id, kind, **extra):
    r = client.post("/statuses", json={"id": status_id, "kind": kind, **extra})
    assert r.status_code == 201, r.text


def add_transition(client, transition_id, src, dst, rules=()):
    r = client.post("/transitions", json={"id": transition_id, "from_status": src, "to_status": dst, "rules": list(rules)})
    assert r.status_code == 201, r.text


def start(client, **fields):
    t = make(client, **fields)
    r = status(client, t["id"], "IN_PROGRESS")
    assert r.status_code == 200, r.text
    return r.json()


def with_testing(client):
    """A 2nd `active` status TESTING reachable from IN_PROGRESS."""
    add_status(client, "TESTING", "active", position=35)
    add_transition(client, "test", "IN_PROGRESS", "TESTING")


def test_active_to_active_keeps_lease(client, clock):
    with_testing(client)
    t = start(client)
    r = status(client, t["id"], "TESTING", lease_id=t["lease_id"])
    assert r.status_code == 200, r.text
    moved = r.json()
    assert (moved["status"], moved["status_kind"]) == ("TESTING", "active")
    assert moved["lease_id"] == t["lease_id"]
    assert moved["lease_expires_at"] == t["lease_expires_at"]


def test_active_to_active_with_lease_seconds_only_extends(client, clock):
    with_testing(client)
    t = start(client)
    clock.advance(10)
    moved = status(client, t["id"], "TESTING", lease_seconds=500).json()
    assert moved["lease_id"] == t["lease_id"]
    assert parse(moved["lease_expires_at"]) == clock.now + timedelta(seconds=500)


def test_heartbeat_works_in_second_active_status(client, clock):
    with_testing(client)
    t = start(client)
    status(client, t["id"], "TESTING")
    r = client.post(f"/tasks/{t['id']}/heartbeat", json={"lease_id": t["lease_id"]})
    assert r.status_code == 200, r.text


def test_missing_transition_is_invalid(client):
    with_testing(client)
    t = make(client)
    r = status(client, t["id"], "TESTING")  # TODO -> TESTING has no row
    assert error(r) == (409, "INVALID_TRANSITION")
    assert get(client, t["id"])["status"] == "TODO"


def test_deleted_default_transition_is_invalid(client):
    assert client.delete("/transitions/reopen").status_code == 204
    t = start(client)
    assert status(client, t["id"], "DONE").status_code == 200
    assert error(status(client, t["id"], "TODO")) == (409, "INVALID_TRANSITION")


def test_unknown_to_is_validation_error(client):
    t = make(client)
    r = status(client, t["id"], "NOPE")
    assert error(r) == (422, "VALIDATION_ERROR")
    detail = r.json()["error"]["details"][0]
    assert (detail["field"], detail["type"]) == ("to", "unknown_status")


def test_entering_review_without_reviewer_is_refused(client):
    add_status(client, "QA", "review", position=45)
    add_transition(client, "to-qa", "TODO", "QA")
    t = make(client)
    assert error(status(client, t["id"], "QA")) == (409, "NO_REVIEWER")


def test_claim_next_picks_second_ready_status(client):
    add_status(client, "BACKLOG", "ready", position=15)
    add_transition(client, "triage", "TODO", "BACKLOG")
    t = make(client, assignee="coder")
    assert status(client, t["id"], "BACKLOG").json()["status"] == "BACKLOG"
    r = claim(client, "coder")
    assert r.status_code == 200, r.text
    claimed = r.json()
    assert claimed["id"] == t["id"]
    assert claimed["status"] == "IN_PROGRESS"
    assert claimed["lease_id"]


def test_claim_next_moves_to_active_default(client):
    add_status(client, "WORKING", "active", position=32)
    assert client.patch("/statuses/WORKING", json={"default": True}).status_code == 200
    make(client, assignee="coder")
    claimed = claim(client, "coder").json()
    assert (claimed["status"], claimed["status_kind"]) == ("WORKING", "active")


def test_lease_expiry_from_second_active_returns_to_default_ready(client, clock):
    with_testing(client)
    t = start(client, assignee="coder")
    status(client, t["id"], "TESTING", lease_seconds=30)
    clock.advance(31)
    make(client)  # a write runs the lease sweep
    after = get(client, t["id"])
    assert after["status"] == "TODO"
    assert after["lease_id"] is None
    assert after["lease_expired_count"] == 1
    assert history(client, t["id"])[-1]["changes"]["status"] == ["TESTING", "TODO"]


def test_custom_reject_transition_needs_review_notes(client):
    add_status(client, "REWORK", "ready", position=25)
    add_transition(client, "send-back", "REVIEW", "REWORK", rules=["reject"])
    t = start(client, reviewer="rev")
    assert status(client, t["id"], "DONE").json()["status"] == "REVIEW"
    r = status(client, t["id"], "REWORK")
    assert error(r) == (422, "REVIEW_NOTES_REQUIRED")
    r = status(client, t["id"], "REWORK", review_notes="fix tests")
    assert r.status_code == 200, r.text
    after = r.json()
    assert (after["status"], after["review_notes"], after["review_rejected_count"]) == ("REWORK", "fix tests", 1)


def test_review_notes_not_allowed_without_reject_rule(client):
    add_status(client, "REWORK", "ready", position=25)
    add_transition(client, "send-back", "REVIEW", "REWORK")
    t = start(client, reviewer="rev")
    status(client, t["id"], "DONE")
    r = status(client, t["id"], "REWORK", review_notes="x")
    assert error(r) == (422, "REVIEW_NOTES_NOT_ALLOWED")
    assert status(client, t["id"], "REWORK").json()["status"] == "REWORK"


def test_dependency_in_second_done_status_counts_as_done(client):
    add_status(client, "ARCHIVED", "done", position=70)
    add_transition(client, "archive", "IN_PROGRESS", "ARCHIVED")
    dep = start(client)
    waiter = make(client, depends=[dep["id"]])
    assert waiter["status"] == "WAITING"
    assert status(client, dep["id"], "ARCHIVED").json()["status"] == "ARCHIVED"
    assert get(client, waiter["id"])["status"] == "TODO"
    # Leaving the done kind sends the dependent back to waiting (K6).
    add_transition(client, "unarchive", "ARCHIVED", "TODO")
    assert status(client, dep["id"], "TODO").json()["status"] == "TODO"
    assert get(client, waiter["id"])["status"] == "WAITING"
