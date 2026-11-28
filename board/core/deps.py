"""Shared request dependencies: transactions and the X-Actor header."""

import sqlite3
from contextlib import contextmanager
from typing import Annotated, Iterator

from fastapi import Depends, Header, Request

from board.core.errors import ApiError


@contextmanager
def read(request: Request) -> Iterator[sqlite3.Connection]:
    with request.app.state.db.transaction() as conn:
        yield conn


@contextmanager
def write(request: Request) -> Iterator[sqlite3.Connection]:
    """Write transaction that first runs the app's `before_write` hook (create_app
    sets it to expire stale leases, so every write sees them).

    The request body runs inside a savepoint: if it fails with an ApiError (e.g. a
    late heartbeat getting LEASE_LOST), only its own changes are undone and the
    lease expiry is still committed.
    """
    error: ApiError | None = None
    with request.app.state.db.transaction(write=True) as conn:
        request.app.state.before_write(conn)
        conn.execute("SAVEPOINT request")
        try:
            yield conn
        except ApiError as e:
            conn.execute("ROLLBACK TO request")
            error = e
        conn.execute("RELEASE request")
    if error is not None:
        raise error


def _actor(x_actor: Annotated[str | None, Header(max_length=64)] = None) -> str | None:
    """Optional `X-Actor` header recorded in the change history."""
    return x_actor


Actor = Annotated[str | None, Depends(_actor)]
