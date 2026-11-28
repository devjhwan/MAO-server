"""Status changes, review stage, claims and leases.

Review stage: a task with a `reviewer` goes IN_PROGRESS -> REVIEW when completed
(instead of DONE). The reviewer role claims it via claim-next (it gets a lease but
stays REVIEW), then approves (-> DONE) or rejects (-> TODO with `review_notes`).
A TODO task that already has artifacts can be resubmitted (TODO -> REVIEW).
"""

import sqlite3
import uuid
from datetime import timedelta
from typing import Any

from board.core import clock, config
from board.core.errors import ApiError
from board.core.helpers import check_version, ph, truncate_bytes
from board.projects.inbox import INBOX_ID
from board.projects.service import require_project
from board.tasks.graph import pending_deps, sync_dependents, update
from board.tasks.models import AUTOMATIC, DONE, IN_PROGRESS, PAUSED, REVIEW, TODO, WAITING, Status, TaskCreate
from board.tasks.queries import effective_priorities, get_task, hydrate, load
from board.tasks.service import create_task
from board.workflow.models import ClaimRequest, HeartbeatRequest, StatusChange

LEASED = (IN_PROGRESS, REVIEW)  # statuses in which a worker can hold a lease

# Manual transitions. Entering WAITING/PAUSED is automatic only; a `to: TODO`
# lands in WAITING instead when dependencies are unfinished, and `to: DONE` from
# IN_PROGRESS lands in REVIEW when the task has a reviewer.
ALLOWED_TRANSITIONS = {
    (TODO, IN_PROGRESS),   # start
    (IN_PROGRESS, DONE),   # complete
    (IN_PROGRESS, TODO),   # release
    (PAUSED, TODO),        # release a paused task (-> WAITING)
    (DONE, TODO),          # reopen
    (REVIEW, DONE),        # approve
    (REVIEW, TODO),        # reject: back to the assignee with review_notes
    (REVIEW, REVIEW),      # release a claimed review (drops the lease, stays queued)
    (TODO, REVIEW),        # resubmit existing work for review (needs reviewer + artifacts)
}


def new_lease(seconds: int | None) -> dict[str, str]:
    expires = clock.utcnow() + timedelta(seconds=seconds or config.LEASE_DEFAULT_SECONDS)
    return {"lease_id": uuid.uuid4().hex, "lease_expires_at": clock.fmt_time(expires)}


def lease_lost(status: str) -> ApiError:
    return ApiError(409, "LEASE_LOST", "lease is no longer held; stop working on this task", status=status)


def _check_transition(task: dict[str, Any], src: Status, dst: Status, req: StatusChange, pending: list[str]) -> None:
    if dst in AUTOMATIC:
        raise ApiError(409, "INVALID_TRANSITION", f"{dst.value} is set automatically from dependency state")
    if src is WAITING or (src is PAUSED and dst is not TODO):
        raise ApiError(409, "DEPENDENCIES_NOT_DONE", f"task is {src.value}; dependencies not done: {', '.join(pending)}", pending=pending)
    if (src, dst) not in ALLOWED_TRANSITIONS:
        raise ApiError(409, "INVALID_TRANSITION", f"cannot change status from {src.value} to {dst.value}")
    if (src, dst) == (TODO, REVIEW):
        if not task["reviewer"]:
            raise ApiError(409, "NO_REVIEWER", "task has no reviewer to resubmit to", field="reviewer")
        if not task["artifacts"]:
            raise ApiError(409, "NOTHING_TO_REVIEW", "task has no artifacts to review", field="artifacts")
    rejecting = (src, dst) == (REVIEW, TODO)
    if rejecting and req.review_notes is None:
        raise ApiError(422, "REVIEW_NOTES_REQUIRED", "rejecting a review needs review_notes", field="review_notes")
    if not rejecting and req.review_notes is not None:
        raise ApiError(422, "REVIEW_NOTES_NOT_ALLOWED", "review_notes is only for rejecting (REVIEW -> TODO)", field="review_notes")


def change_status(conn: sqlite3.Connection, task_id: str, req: StatusChange, actor: str | None) -> dict[str, Any]:
    task = load(conn, task_id)
    check_version(task, req.expected_version)
    if req.lease_id is not None and req.lease_id != task["lease_id"]:
        raise lease_lost(task["status"])
    src, dst = Status(task["status"]), req.to
    pending = pending_deps(conn, task["depends"])
    _check_transition(task, src, dst, req, pending)

    final, meta = dst, None
    if (src, dst) == (IN_PROGRESS, DONE) and task["reviewer"]:
        final, meta = REVIEW, {"reviewer": task["reviewer"]}
    elif dst is TODO and pending:
        final, meta = WAITING, {"pending": pending}

    # Assignee is never cleared; a release returns the task to its worker's queue.
    values: dict[str, Any] = {"status": final.value, "assignee": req.assignee or task["assignee"]}
    if final is IN_PROGRESS:
        values.update(new_lease(req.lease_seconds))
    escalate = False
    if (src, dst) == (REVIEW, TODO):
        rejections = task["review_rejected_count"] + 1
        values.update(review_notes=req.review_notes, review_rejected_count=rejections)
        limit = config.REVIEW_MAX_REJECTIONS
        escalate = limit > 0 and rejections % limit == 0
        if escalate:
            meta = {**(meta or {}), "escalated": True, "rejections": rejections}
    elif (src, final) == (REVIEW, DONE) or (src, dst) == (TODO, REVIEW):
        values["review_notes"] = ""  # approved, or a resubmit overrides the last rejection (history keeps it)
        if src is TODO:
            meta = {"resubmitted": True, "reviewer": task["reviewer"]}
    if req.artifacts is not None:
        values["artifacts"] = req.artifacts
    update(conn, task, values, event="status_changed", actor=actor, meta=meta)
    if (src is DONE) != (final is DONE):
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
    """Atomically pick the next task for `req.assignee` and lease it.

    Candidates: TODO tasks assigned to it (-> IN_PROGRESS), and unclaimed REVIEW
    tasks whose reviewer it is (stay REVIEW, get a lease), all within
    `req.project_id` (omitted: the inbox project). Order: highest effective priority,
    then oldest. Must run inside a write (BEGIN IMMEDIATE) transaction.
    """
    project_id = INBOX_ID if req.project_id is None else req.project_id
    require_project(conn, project_id)
    rows = conn.execute(
        "SELECT * FROM tasks WHERE project_id = ? AND ((status = ? AND assignee = ?) "
        "OR (status = ? AND reviewer = ? AND lease_id IS NULL)) ORDER BY num",
        (project_id, TODO.value, req.assignee, REVIEW.value, req.assignee),
    ).fetchall()
    if not rows:
        return None
    effective = effective_priorities(conn)
    task = hydrate(conn, [min(rows, key=lambda r: (effective[r["id"]][0], r["num"]))], with_effective=False)[0]
    lease = new_lease(req.lease_seconds)
    if task["status"] == REVIEW.value:
        update(conn, task, lease, event="claimed", actor=actor or req.assignee, meta={"stage": "review"})
    else:
        update(conn, task, {"status": IN_PROGRESS.value, "assignee": req.assignee, **lease}, event="claimed", actor=actor or req.assignee)
    return get_task(conn, task["id"])


def expire_leases(conn: sqlite3.Connection) -> int:
    """Reclaim tasks whose lease ran out: IN_PROGRESS returns to TODO (same
    assignee's queue); a claimed REVIEW stays REVIEW for another reviewer."""
    rows = conn.execute(
        f"SELECT * FROM tasks WHERE status IN ({ph(len(LEASED))}) AND lease_expires_at <= ? ORDER BY num",
        (*[s.value for s in LEASED], clock.now()),
    ).fetchall()
    for task in hydrate(conn, rows, with_effective=False):
        values: dict[str, Any] = {"lease_expired_count": task["lease_expired_count"] + 1}
        if task["status"] == IN_PROGRESS.value:
            values["status"] = TODO.value
        else:
            values.update(lease_id=None, lease_expires_at=None)
        update(conn, task, values, event="lease_expired", actor="system",
               meta={"lease_id": task["lease_id"], "expired_at": task["lease_expires_at"]})
    return len(rows)


def heartbeat(conn: sqlite3.Connection, task_id: str, req: HeartbeatRequest) -> dict[str, str]:
    """Extend the lease. No version bump or event, so heartbeats don't flood history."""
    task = load(conn, task_id)
    if Status(task["status"]) not in LEASED or task["lease_id"] != req.lease_id:
        raise lease_lost(task["status"])
    expires = new_lease(req.lease_seconds)["lease_expires_at"]
    conn.execute("UPDATE tasks SET lease_expires_at = ? WHERE id = ?", (expires, task_id))
    return {"task_id": task_id, "lease_id": req.lease_id, "lease_expires_at": expires}
