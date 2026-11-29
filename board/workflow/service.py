"""Status changes, review stage, claims and leases, driven by the `transitions`
table and status kinds (docs/design/statuses.md 5.4, 5.5 K2-K6, K10-K13).

A manual change must match a row of `transitions`; its rules add checks and
effects. Review stage (default set): `complete` (IN_PROGRESS -> DONE, rule
`review_gate`) lands in the default `review` status when the task has a `reviewer`.
The reviewer claims it via claim-next (lease only, status kept), then approves
(rule `approve`) or rejects (rule `reject`, needs `review_notes`). A ready task that
already has artifacts can be resubmitted (rule `resubmit`).
"""

import sqlite3
import uuid
from datetime import timedelta
from typing import Any

from board.auth import context as auth_context
from board.core import clock, config
from board.core.errors import ApiError
from board.core.helpers import check_version, ph, truncate_bytes
from board.projects.inbox import INBOX_ID
from board.projects.service import require_project
from board.statuses.models import AUTOMATIC_KINDS, Kind, Rule
from board.statuses.service import StatusSet, find_transition
from board.tasks.graph import pending_deps, sync_dependents, update
from board.tasks.models import TaskCreate
from board.tasks.queries import effective_priorities, get_task, hydrate, load
from board.tasks.service import create_task
from board.workflow.models import ClaimRequest, HeartbeatRequest, StatusChange

LEASED_KINDS = (Kind.ACTIVE, Kind.REVIEW)  # kinds in which a worker can hold a lease (K12)


def new_lease(seconds: int | None) -> dict[str, str]:
    expires = clock.utcnow() + timedelta(seconds=seconds or config.LEASE_DEFAULT_SECONDS)
    return {"lease_id": uuid.uuid4().hex, "lease_expires_at": clock.fmt_time(expires)}


def lease_lost(status: str) -> ApiError:
    return ApiError(409, "LEASE_LOST", "lease is no longer held; stop working on this task", status=status)


def _check_known(statuses: StatusSet, to: str) -> Kind:
    """Unknown `to`: same 422 VALIDATION_ERROR shape as a request validation error."""
    if to not in statuses:
        message = f"unknown status {to!r}"
        raise ApiError(
            422, "VALIDATION_ERROR", f"to: {message}",
            details=[{"field": "to", "type": "unknown_status", "message": message}],
        )
    return statuses.kind(to)


def _check_transition(
    conn: sqlite3.Connection, task: dict[str, Any], statuses: StatusSet, req: StatusChange, pending: list[str],
) -> list[Rule]:
    """5.6 order after fencing: `to` -> K2 -> K3 -> transitions table -> K13 -> rules.
    Returns the matched transition's rules."""
    src, dst = task["status"], req.to
    dst_kind = _check_known(statuses, dst)
    src_kind = statuses.kind(src)
    if dst_kind in AUTOMATIC_KINDS:
        raise ApiError(409, "INVALID_TRANSITION", f"{dst} is set automatically from dependency state")
    if src_kind is Kind.WAITING or (src_kind is Kind.PAUSED and dst_kind is not Kind.READY):
        raise ApiError(409, "DEPENDENCIES_NOT_DONE", f"task is {src}; dependencies not done: {', '.join(pending)}", pending=pending)
    transition = find_transition(conn, src, dst)
    if transition is None:
        raise ApiError(409, "INVALID_TRANSITION", f"cannot change status from {src} to {dst}")
    rules = [Rule(r) for r in transition["rules"]]
    if dst_kind is Kind.REVIEW and src_kind is not Kind.REVIEW and not task["reviewer"]:
        raise ApiError(409, "NO_REVIEWER", "task has no reviewer to send it to", field="reviewer")
    if Rule.RESUBMIT in rules and not task["artifacts"]:
        raise ApiError(409, "NOTHING_TO_REVIEW", "task has no artifacts to review", field="artifacts")
    rejecting = Rule.REJECT in rules
    if rejecting and req.review_notes is None:
        raise ApiError(422, "REVIEW_NOTES_REQUIRED", "rejecting a review needs review_notes", field="review_notes")
    if not rejecting and req.review_notes is not None:
        raise ApiError(422, "REVIEW_NOTES_NOT_ALLOWED", "review_notes is only for transitions with the reject rule", field="review_notes")
    return rules


def change_status(conn: sqlite3.Connection, task_id: str, req: StatusChange, actor: str | None) -> dict[str, Any]:
    task = load(conn, task_id)
    check_version(task, req.expected_version)
    if req.lease_id is not None and req.lease_id != task["lease_id"]:
        raise lease_lost(task["status"])
    statuses = StatusSet.load(conn)
    pending = pending_deps(conn, task["depends"])
    rules = _check_transition(conn, task, statuses, req, pending)
    src_kind = statuses.kind(task["status"])

    final, meta = req.to, None
    if Rule.REVIEW_GATE in rules and task["reviewer"]:
        final, meta = statuses.default(Kind.REVIEW), {"reviewer": task["reviewer"]}
    elif statuses.kind(final) is Kind.READY and pending:  # K4
        final, meta = statuses.waiting, {"pending": pending}
    final_kind = statuses.kind(final)

    # Assignee is never cleared; a release returns the task to its worker's queue.
    values: dict[str, Any] = {"status": final, "assignee": req.assignee or task["assignee"]}
    if final_kind is Kind.ACTIVE:  # K5: a new lease on entering `active`; active -> active keeps it
        if src_kind is not Kind.ACTIVE:
            values.update(new_lease(req.lease_seconds))
        elif req.lease_seconds is not None:
            values["lease_expires_at"] = new_lease(req.lease_seconds)["lease_expires_at"]
    escalate = False
    if Rule.REJECT in rules:
        rejections = task["review_rejected_count"] + 1
        values.update(review_notes=req.review_notes, review_rejected_count=rejections)
        limit = config.REVIEW_MAX_REJECTIONS
        escalate = limit > 0 and rejections % limit == 0
        if escalate:
            meta = {**(meta or {}), "escalated": True, "rejections": rejections}
    elif Rule.APPROVE in rules or Rule.RESUBMIT in rules:
        values["review_notes"] = ""  # approved, or a resubmit overrides the last rejection (history keeps it)
        if Rule.RESUBMIT in rules:
            meta = {"resubmitted": True, "reviewer": task["reviewer"]}
    if req.artifacts is not None:
        values["artifacts"] = req.artifacts
    update(conn, task, values, event="status_changed", actor=actor, meta=meta)
    if (src_kind is Kind.DONE) != (final_kind is Kind.DONE):  # K6
        sync_dependents(conn, task_id, actor)
    if escalate:
        _escalate_rejections(conn, load(conn, task_id))
    return get_task(conn, task_id)


def _escalate_rejections(conn: sqlite3.Connection, task: dict[str, Any]) -> None:
    """Circuit breaker: stop the work/review loop with a blocker the rejected task
    waits for. Whoever handles it decides the fix (clarify the spec, split,
    reassign, or override the review), then completes it to resume the task."""
    head = (
        f"{task['id']} ({task['assignee']}, reviewer {task['reviewer']}) was rejected "
        f"{task['review_rejected_count']} times. Decide: clarify spec/criteria, split, reassign, "
        "or approve over the review. Last notes: "
    )
    create_task(conn, TaskCreate(
        goal=f"Resolve repeated review rejection of {task['id']}",
        assignee=config.ESCALATION_ASSIGNEE,
        context=truncate_bytes(head + task["review_notes"], config.CONTEXT_MAX_BYTES),
        acceptance_criteria=[
            f"{task['id']} is changed so it can pass review (or approved/abandoned), "
            "and the reason is recorded in its context"
        ],
        dependents=[task["id"]],
    ), actor="system")


def claim_next(conn: sqlite3.Connection, req: ClaimRequest, actor: str | None) -> dict[str, Any] | None:
    """Atomically pick the next task for `req.assignee` and lease it (K10).

    Candidates: tasks in any `ready` status assigned to it (-> the default `active`
    status), and unclaimed tasks in any `review` status whose reviewer it is (status
    kept, get a lease), all within `req.project_id` (omitted: the inbox project).
    Order: highest effective priority, then oldest. Must run inside a write
    (BEGIN IMMEDIATE) transaction.
    """
    project_id = INBOX_ID if req.project_id is None else req.project_id
    require_project(conn, project_id)
    statuses = StatusSet.load(conn)
    ready, review = statuses.ids(Kind.READY), statuses.ids(Kind.REVIEW)
    rows = conn.execute(
        f"SELECT * FROM tasks WHERE project_id = ? AND ((status IN ({ph(len(ready))}) AND assignee = ?) "
        f"OR (status IN ({ph(len(review))}) AND reviewer = ? AND lease_id IS NULL)) ORDER BY num",
        (project_id, *ready, req.assignee, *review, req.assignee),
    ).fetchall()
    if not rows:
        return None
    effective = effective_priorities(conn)
    task = hydrate(conn, [min(rows, key=lambda r: (effective[r["id"]][0], r["num"]))], with_effective=False)[0]
    lease = new_lease(req.lease_seconds)
    if statuses.kind(task["status"]) is Kind.REVIEW:
        update(conn, task, lease, event="claimed", actor=actor or req.assignee, meta={"stage": "review"})
    else:
        update(conn, task, {"status": statuses.default(Kind.ACTIVE), "assignee": req.assignee, **lease},
               event="claimed", actor=actor or req.assignee)
    return get_task(conn, task["id"])


def expire_leases(conn: sqlite3.Connection) -> int:
    """Reclaim tasks whose lease ran out (K11): an `active` task returns to the
    default `ready` status (same assignee's queue); a claimed `review` task keeps
    its status for another reviewer. Runs as the system: its events get no token
    even when a request's before_write hook triggers it (deploy.md 5.7)."""
    reset = auth_context.principal.set(None)
    try:
        return _expire_leases(conn)
    finally:
        auth_context.principal.reset(reset)


def _expire_leases(conn: sqlite3.Connection) -> int:
    statuses = StatusSet.load(conn)
    leased = statuses.ids(*LEASED_KINDS)
    rows = conn.execute(
        f"SELECT * FROM tasks WHERE status IN ({ph(len(leased))}) AND lease_expires_at <= ? ORDER BY num",
        (*leased, clock.now()),
    ).fetchall()
    for task in hydrate(conn, rows, with_effective=False):
        values: dict[str, Any] = {"lease_expired_count": task["lease_expired_count"] + 1}
        if statuses.kind(task["status"]) is Kind.ACTIVE:
            values["status"] = statuses.default(Kind.READY)
        else:
            values.update(lease_id=None, lease_expires_at=None)
        update(conn, task, values, event="lease_expired", actor="system",
               meta={"lease_id": task["lease_id"], "expired_at": task["lease_expires_at"]})
    return len(rows)


def heartbeat(conn: sqlite3.Connection, task_id: str, req: HeartbeatRequest) -> dict[str, str]:
    """Extend the lease (K12). No version bump or event, so heartbeats don't flood history."""
    task = load(conn, task_id)
    if StatusSet.load(conn).kind(task["status"]) not in LEASED_KINDS or task["lease_id"] != req.lease_id:
        raise lease_lost(task["status"])
    expires = new_lease(req.lease_seconds)["lease_expires_at"]
    conn.execute("UPDATE tasks SET lease_expires_at = ? WHERE id = ?", (expires, task_id))
    return {"task_id": task_id, "lease_id": req.lease_id, "lease_expires_at": expires}
