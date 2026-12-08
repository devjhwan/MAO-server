"""Shared request dependencies: transactions and the X-Actor header."""

import sqlite3
from contextlib import contextmanager
from typing import Annotated, Iterator

from fastapi import Depends, Header, Request


@contextmanager
def read(request: Request) -> Iterator[sqlite3.Connection]:
    with request.app.state.db.transaction() as conn:
        yield conn


@contextmanager
def write(request: Request) -> Iterator[sqlite3.Connection]:
    """Write transaction: a request that fails leaves no changes."""
    with request.app.state.db.transaction(write=True) as conn:
        yield conn


def _actor(x_actor: Annotated[str | None, Header(max_length=64)] = None) -> str | None:
    """Optional `X-Actor` header recorded in the change history."""
    return x_actor


Actor = Annotated[str | None, Depends(_actor)]
