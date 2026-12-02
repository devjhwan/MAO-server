"""Workflow rows, state changes and the checks around them (docs/design/workflow-model.md 4)."""

import sqlite3
from typing import Any

from board.core import config
from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import ph
from board.events.service import record

ACTIVE = ("in_progress", "awaiting_human", "awaiting_verification")
TERMINAL = ("done", "abandoned")


def resolve(raw: str) -> str:
    return raw.upper()


def load(conn: sqlite3.Connection, workflow_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM workflows WHERE id = ?", (resolve(workflow_id),)).fetchone()
    if row is None:
        raise ApiError(404, "WORKFLOW_NOT_FOUND", f"workflow {workflow_id} not found")
    return dict(row)


def require_open(wf: dict[str, Any]) -> None:
    if wf["legacy"]:
        raise ApiError(409, "LEGACY_WORKFLOW", f"{wf['id']} holds migrated tasks and is read-only")
    if wf["state"] in TERMINAL:
        raise ApiError(409, "WORKFLOW_CLOSED", f"{wf['id']} is {wf['state']}")


def bump(conn: sqlite3.Connection, workflow_id: str, **cols: Any) -> None:
    sets = [f"{c} = ?" for c in cols] + ["version = version + 1", "updated_at = ?"]
    conn.execute(f"UPDATE workflows SET {', '.join(sets)} WHERE id = ?", [*cols.values(), now(), workflow_id])


def set_state(conn: sqlite3.Connection, wf: dict[str, Any], to: str, actor: str | None,
              meta: dict[str, Any] | None = None, **cols: Any) -> dict[str, Any]:
    """Move `wf` to `to` (plus extra columns), record the event, return the new row."""
    if to in ACTIVE and wf["started_at"] is None:
        cols.setdefault("started_at", now())
    if to in TERMINAL:
        cols.setdefault("done_at", now())
    bump(conn, wf["id"], state=to, **cols)
    after = load(conn, wf["id"])
    changes = {"state": [wf["state"], to], **{c: [wf[c], after[c]] for c in cols if wf[c] != after[c]}}
    record(conn, "workflow", wf["id"], "state_changed", actor, project_id=wf["project_id"], workflow_id=wf["id"],
           version=after["version"], changes=changes, meta=meta)
    return after


def criteria_count(conn: sqlite3.Connection, workflow_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM criteria WHERE workflow_id = ? AND state != 'removed'", (workflow_id,)
    ).fetchone()[0]


def check_criteria_count(n: int) -> None:
    if not config.CRITERIA_MIN <= n <= config.CRITERIA_MAX:
        raise ApiError(
            422, "CRITERIA_COUNT",
            f"a workflow needs {config.CRITERIA_MIN}-{config.CRITERIA_MAX} exit criteria (has {n})", count=n,
        )


def repos_of(conn: sqlite3.Connection, workflow_id: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT repo FROM workflow_repos WHERE workflow_id = ? ORDER BY repo", (workflow_id,))]


def check_capacity(conn: sqlite3.Connection, wf: dict[str, Any], repos: list[str] | None = None) -> None:
    """409 CAPACITY if making `wf` active breaks a cap (4.3). `repos` defaults to its own."""
    active = ph(len(ACTIVE))
    n = conn.execute(
        f"SELECT COUNT(*) FROM workflows WHERE state IN ({active}) AND id != ?", [*ACTIVE, wf["id"]]
    ).fetchone()[0]
    if wf["state"] not in ACTIVE and n >= config.MAX_ACTIVE_WORKFLOWS:
        raise ApiError(409, "CAPACITY", f"{n} workflows are already active (max {config.MAX_ACTIVE_WORKFLOWS})", active=n)
    for repo in repos if repos is not None else repos_of(conn, wf["id"]):
        others = [r[0] for r in conn.execute(
            f"SELECT w.id FROM workflows w JOIN workflow_repos r ON r.workflow_id = w.id"
            f" WHERE w.state IN ({active}) AND w.id != ? AND w.project_id = ? AND r.repo = ? ORDER BY w.id",
            [*ACTIVE, wf["id"], wf["project_id"], repo],
        )]
        if len(others) >= config.MAX_ACTIVE_PER_REPO:
            raise ApiError(
                409, "CAPACITY", f"repo {repo} is already used by active workflow(s) {', '.join(others)}",
                repo=repo, workflows=others,
            )


def depends_of(conn: sqlite3.Connection, workflow_id: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT depends_on FROM workflow_depends WHERE workflow_id = ? ORDER BY depends_on", (workflow_id,)
    )]


def check_depends_done(conn: sqlite3.Connection, workflow_id: str) -> None:
    pending = [r[0] for r in conn.execute(
        "SELECT w.id FROM workflow_depends d JOIN workflows w ON w.id = d.depends_on"
        " WHERE d.workflow_id = ? AND w.state != 'done' ORDER BY w.id", (workflow_id,),
    )]
    if pending:
        raise ApiError(409, "DEPENDS_NOT_DONE", f"waiting for {', '.join(pending)}", pending=pending)


def check_can_activate(conn: sqlite3.Connection, wf: dict[str, Any]) -> None:
    check_depends_done(conn, wf["id"])
    check_capacity(conn, wf)


def open_blocking(conn: sqlite3.Connection, workflow_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM requests WHERE workflow_id = ? AND state = 'open' AND blocking = 1"
        " AND kind NOT IN ('interpretation', 'verification')", (workflow_id,),
    ).fetchone()[0]


def sync_waiting(conn: sqlite3.Connection, workflow_id: str, actor: str | None) -> None:
    """in_progress <-> awaiting_human by open blocking requests (4.2, automatic)."""
    wf = load(conn, workflow_id)
    n = open_blocking(conn, workflow_id)
    if wf["state"] == "in_progress" and n:
        set_state(conn, wf, "awaiting_human", actor, meta={"automatic": True, "open_blocking": n})
    elif wf["state"] == "awaiting_human" and not n:
        set_state(conn, wf, "in_progress", actor, meta={"automatic": True})
