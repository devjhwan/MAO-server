"""Statuses and transitions: definition checks, StatusSet, seeding at startup
(docs/design/statuses.md 5.2-5.3, 5.5, 5.7).

Each check_* raises the ApiError the HTTP API returns for that case, so the API and
the seed share them. Seeding turns any failure into a RuntimeError (server won't start)."""

import json
import logging
import sqlite3
from pathlib import Path
from typing import Iterable

from pydantic import ValidationError

from board.core import config
from board.core.clock import now
from board.core.errors import ApiError
from board.core.helpers import dumps
from board.statuses.models import (
    AUTOMATIC_KINDS, RULE_KINDS, SINGLETON_KINDS, Kind, Rule, StatusCreate, StatusDefaults, TransitionCreate,
)

log = logging.getLogger("mao")


class StatusSet:
    """The statuses table as read once inside a transaction. Not cached across
    transactions so status edits are seen in DB order."""

    def __init__(self, rows: Iterable[sqlite3.Row | dict]) -> None:
        self._order: list[str] = []
        self._kinds: dict[str, Kind] = {}
        self._defaults: dict[Kind, str] = {}
        for r in rows:
            kind = Kind(r["kind"])
            self._order.append(r["id"])
            self._kinds[r["id"]] = kind
            if r["is_default"]:
                self._defaults[kind] = r["id"]

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> "StatusSet":
        return cls(conn.execute("SELECT id, kind, is_default FROM statuses ORDER BY position, id"))

    def __contains__(self, status_id: str) -> bool:
        return status_id in self._kinds

    def kind(self, status_id: str) -> Kind:
        """Kind of a status; KeyError if unknown."""
        return self._kinds[status_id]

    def default(self, kind: Kind) -> str:
        """The default status of a kind (target of the server's automatic moves)."""
        return self._defaults[kind]

    def ids(self, *kinds: Kind) -> list[str]:
        """Status ids of the given kinds (all if none), in board order (position, id)."""
        return [s for s in self._order if not kinds or self._kinds[s] in kinds]

    @property
    def waiting(self) -> str:
        return self._defaults[Kind.WAITING]

    @property
    def paused(self) -> str:
        return self._defaults[Kind.PAUSED]


# --- definition checks (shared with the HTTP API) -------------------------------

def check_status_count(conn: sqlite3.Connection) -> None:
    """Room for one more status."""
    n = conn.execute("SELECT COUNT(*) FROM statuses").fetchone()[0]
    if n >= config.STATUSES_MAX:
        raise ApiError(422, "TOO_MANY_STATUSES", f"at most {config.STATUSES_MAX} statuses")


def check_transition_count(conn: sqlite3.Connection) -> None:
    """Room for one more transition."""
    n = conn.execute("SELECT COUNT(*) FROM transitions").fetchone()[0]
    if n >= config.TRANSITIONS_MAX:
        raise ApiError(422, "TOO_MANY_TRANSITIONS", f"at most {config.TRANSITIONS_MAX} transitions")


def check_status_new(conn: sqlite3.Connection, status_id: str) -> None:
    if conn.execute("SELECT 1 FROM statuses WHERE id = ?", (status_id,)).fetchone():
        raise ApiError(409, "STATUS_EXISTS", f"status {status_id} already exists", field="id")


def check_not_singleton(conn: sqlite3.Connection, kind: Kind) -> None:
    """waiting and paused have exactly one status: no second one."""
    if kind in SINGLETON_KINDS:
        row = conn.execute("SELECT id FROM statuses WHERE kind = ?", (kind.value,)).fetchone()
        if row:
            raise ApiError(
                409, "KIND_IS_SINGLETON", f"kind {kind.value} has exactly one status ({row['id']})", field="kind",
            )


def check_known_status(statuses: StatusSet, field: str, status_id: str) -> Kind:
    """A transition end must be an existing status; returns its kind."""
    if status_id not in statuses:
        raise ApiError(422, "UNKNOWN_STATUS", f"unknown status {status_id!r}", field=field, status=status_id)
    return statuses.kind(status_id)


def check_not_automatic(from_kind: Kind, to_kind: Kind) -> None:
    """Manual transitions never enter waiting/paused, never leave waiting, and leave
    paused only for a ready status."""
    if to_kind in AUTOMATIC_KINDS:
        raise ApiError(
            422, "AUTOMATIC_STATUS", f"kind {to_kind.value} is set automatically from dependency state",
            field="to_status",
        )
    if from_kind == Kind.WAITING:
        raise ApiError(
            422, "AUTOMATIC_STATUS", "kind waiting is left automatically when dependencies are done",
            field="from_status",
        )
    if from_kind == Kind.PAUSED and to_kind != Kind.READY:
        raise ApiError(
            422, "AUTOMATIC_STATUS", f"kind paused can only go to kind ready, not {to_kind.value}",
            field="to_status",
        )


def check_rules(rules: Iterable[Rule], from_kind: Kind, to_kind: Kind) -> None:
    """Each rule applies only between the kinds it was written for (5.4)."""
    for rule in rules:
        want = RULE_KINDS[rule]
        if (from_kind, to_kind) != want:
            raise ApiError(
                422, "RULE_NOT_APPLICABLE",
                f"rule {rule.value} needs {want[0].value} -> {want[1].value}, got {from_kind.value} -> {to_kind.value}",
                field="rules", rule=rule.value,
            )


def check_transition_new(conn: sqlite3.Connection, transition_id: str, from_status: str, to_status: str) -> None:
    row = conn.execute(
        "SELECT id FROM transitions WHERE id = ? OR (from_status = ? AND to_status = ?)",
        (transition_id, from_status, to_status),
    ).fetchone()
    if row:
        raise ApiError(
            409, "TRANSITION_EXISTS",
            f"transition {row['id']} already exists (same id or {from_status} -> {to_status})",
        )


def check_default_set(defs: list[StatusCreate]) -> None:
    """A whole status set: every kind present, waiting/paused exactly once, every
    other kind exactly one default. Raises ValueError (seed only; the API keeps
    these invariants per change)."""
    for kind in Kind:
        of_kind = [d for d in defs if d.kind == kind]
        if not of_kind:
            raise ValueError(f"no status of kind {kind.value}")
        if kind in SINGLETON_KINDS:
            if len(of_kind) > 1:
                raise ValueError(f"kind {kind.value} must have exactly one status, got {len(of_kind)}")
            continue
        defaults = [d.id for d in of_kind if d.default]
        if len(defaults) != 1:
            raise ValueError(f"kind {kind.value} must have exactly one default status, got {defaults or 'none'}")


# --- writes ---------------------------------------------------------------------

def insert_status(conn: sqlite3.Connection, data: StatusCreate) -> None:
    """Checks and inserts one status (version 1). Singletons are always default."""
    check_status_new(conn, data.id)
    check_not_singleton(conn, data.kind)
    check_status_count(conn)
    position = data.position
    if position is None:
        position = conn.execute("SELECT COALESCE(MAX(position), 0) + 10 FROM statuses").fetchone()[0]
    is_default = data.default or data.kind in SINGLETON_KINDS
    ts = now()
    conn.execute(
        "INSERT INTO statuses (id, kind, label, description, position, is_default, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (data.id, data.kind.value, data.label or data.id, data.description, position, int(is_default), ts, ts),
    )


def insert_transition(conn: sqlite3.Connection, data: TransitionCreate, statuses: StatusSet) -> None:
    """Checks and inserts one transition (version 1)."""
    from_kind = check_known_status(statuses, "from_status", data.from_status)
    to_kind = check_known_status(statuses, "to_status", data.to_status)
    check_not_automatic(from_kind, to_kind)
    check_rules(data.rules, from_kind, to_kind)
    check_transition_new(conn, data.id, data.from_status, data.to_status)
    check_transition_count(conn)
    ts = now()
    conn.execute(
        "INSERT INTO transitions (id, from_status, to_status, rules, description, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
        (data.id, data.from_status, data.to_status, dumps([r.value for r in data.rules]), data.description, ts, ts),
    )


# --- startup --------------------------------------------------------------------

def _load_defaults(path: Path) -> StatusDefaults:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read: {e}") from e
    try:
        return StatusDefaults.model_validate(raw)
    except ValidationError as e:
        errors = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        raise ValueError(errors) from e


def seed_statuses(conn: sqlite3.Connection, path: str | Path | None = None) -> bool:
    """Fill statuses and transitions from the defaults file when `statuses` is empty
    (an empty `transitions` alone is left alone: the user may have removed them all).
    Returns whether it seeded. Raises RuntimeError on an invalid file."""
    if conn.execute("SELECT 1 FROM statuses LIMIT 1").fetchone():
        return False
    path = Path(path or config.STATUS_DEFAULTS_PATH)
    try:
        defaults = _load_defaults(path)
        check_default_set(defaults.statuses)
        for s in defaults.statuses:
            _seed_item(insert_status, conn, s)
        statuses = StatusSet.load(conn)
        for t in defaults.transitions:
            _seed_item(insert_transition, conn, t, statuses)
    except ValueError as e:
        raise RuntimeError(f"invalid status defaults {path}: {e}") from e
    log.info("seeded %d statuses and %d transitions from %s", len(defaults.statuses), len(defaults.transitions), path)
    return True


def _seed_item(insert, conn: sqlite3.Connection, item, *args) -> None:
    try:
        insert(conn, item, *args)
    except ApiError as e:
        field = f" ({e.field})" if e.field else ""
        raise ValueError(f"{item.id}{field}: {e.code}: {e.message}") from e


def check_task_statuses(conn: sqlite3.Connection) -> None:
    """Every tasks.status must be a known status (there is no FK); RuntimeError if not."""
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks WHERE status NOT IN (SELECT id FROM statuses)"
        " GROUP BY status ORDER BY status"
    ).fetchall()
    if rows:
        found = ", ".join(f"{r['status']} ({r['n']})" for r in rows)
        raise RuntimeError(f"tasks use unknown statuses: {found}; add them to the defaults file or fix the rows")
