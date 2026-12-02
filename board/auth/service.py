"""API tokens (docs/design/deploy.md 5.2, 5.3): creation, hashing, lookup, startup checks.

Only the SHA-256 hex of a token is stored; the plaintext is returned once by
`create_token`. MAO_ADMIN_TOKEN is never stored and authenticates as `admin-env`.
"""

import hashlib
import hmac
import secrets
import sqlite3
import threading
from datetime import datetime

from board.auth.context import Principal
from board.core import clock

SCOPES = ("read", "write", "admin")  # each includes the ones before it
PLAINTEXT_PREFIX = "mao_"
ID_PREFIX = "tok_"
ADMIN_ENV_NAME = "admin-env"
ADMIN_TOKEN_MIN_LENGTH = 32
LAST_USED_INTERVAL_SECONDS = 60


def check_settings(auth: str, admin_token: str | None) -> bool:
    """Validate MAO_AUTH / MAO_ADMIN_TOKEN; returns True when auth is on."""
    if auth not in ("on", "off"):
        raise RuntimeError("MAO_AUTH must be on or off")
    if admin_token is not None and len(admin_token) < ADMIN_TOKEN_MIN_LENGTH:
        raise RuntimeError(f"MAO_ADMIN_TOKEN must be at least {ADMIN_TOKEN_MIN_LENGTH} characters")
    return auth == "on"


def check_admin_available(conn: sqlite3.Connection, admin_token: str | None) -> None:
    """With MAO_AUTH=on someone must be able to manage tokens."""
    if admin_token is None and not has_admin_token(conn):
        raise RuntimeError("MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token")


def has_admin_token(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM api_tokens WHERE scope = 'admin' AND revoked_at IS NULL LIMIT 1"
    ).fetchone()
    return row is not None


def scope_allows(have: str, need: str) -> bool:
    return SCOPES.index(have) >= SCOPES.index(need)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return PLAINTEXT_PREFIX + secrets.token_urlsafe(32)


def create_token(conn: sqlite3.Connection, name: str, scope: str, kind: str = "agent") -> tuple[str, str]:
    """Insert a token and return `(id, plaintext token)`. The plaintext is not stored."""
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    if kind not in ("human", "agent"):
        raise ValueError(f"unknown kind {kind!r}")
    token = new_token()
    while True:
        new_id = ID_PREFIX + secrets.token_hex(4)
        if conn.execute("SELECT 1 FROM api_tokens WHERE id = ?", (new_id,)).fetchone() is None:
            break
    token_id = new_id
    conn.execute(
        "INSERT INTO api_tokens (id, name, scope, kind, hash, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (token_id, name, scope, kind, hash_token(token), clock.now()),
    )
    return token_id, token


def revoke_token(conn: sqlite3.Connection, token_id: str) -> bool:
    """Set `revoked_at`; False if the token is unknown or already revoked."""
    cur = conn.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (clock.now(), token_id),
    )
    return cur.rowcount == 1


class LastUsed:
    """Decides when to write `last_used_at`: at most once per
    LAST_USED_INTERVAL_SECONDS per token (last write time kept in process memory)."""

    def __init__(self) -> None:
        self._written: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def due(self, token_id: str, now: datetime) -> bool:
        with self._lock:
            last = self._written.get(token_id)
            if last is not None and (now - last).total_seconds() < LAST_USED_INTERVAL_SECONDS:
                return False
            self._written[token_id] = now
            return True


def authenticate(db, token: str, admin_token: str | None, last_used: LastUsed) -> Principal | None:
    """Principal for a bearer token, or None if it is unknown or revoked."""
    if admin_token is not None and hmac.compare_digest(token.encode("utf-8"), admin_token.encode("utf-8")):
        return Principal(ADMIN_ENV_NAME, "admin", "human")
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT id, name, scope, kind FROM api_tokens WHERE hash = ? AND revoked_at IS NULL",
            (hash_token(token),),
        ).fetchone()
    if row is None:
        return None
    now = clock.utcnow()
    if last_used.due(row["id"], now):
        with db.transaction(write=True) as conn:
            conn.execute(
                "UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (clock.fmt_time(now), row["id"])
            )
    return Principal(row["name"], row["scope"], row["kind"])


INFO_COLUMNS = "id, name, scope, kind, created_at, last_used_at, revoked_at"  # never `hash`


def name_taken(conn: sqlite3.Connection, name: str) -> bool:
    """Names stay taken after revoke (deploy.md 5.3)."""
    return conn.execute("SELECT 1 FROM api_tokens WHERE name = ?", (name,)).fetchone() is not None


def get_token(conn: sqlite3.Connection, token_id: str) -> dict | None:
    row = conn.execute(f"SELECT {INFO_COLUMNS} FROM api_tokens WHERE id = ?", (token_id,)).fetchone()
    return dict(row) if row is not None else None


def list_tokens(conn: sqlite3.Connection) -> list[dict]:
    """All tokens (revoked included) by creation time, without the hash."""
    rows = conn.execute(f"SELECT {INFO_COLUMNS} FROM api_tokens ORDER BY created_at, rowid").fetchall()
    return [dict(r) for r in rows]
