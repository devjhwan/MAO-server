"""Shared request helpers: transactions."""

from contextlib import AbstractContextManager
from sqlite3 import Connection

from fastapi import Request


def read(request: Request) -> AbstractContextManager[Connection]:
    return request.app.state.db.transaction()


def write(request: Request) -> AbstractContextManager[Connection]:
    """Write transaction: a request that fails leaves no changes."""
    return request.app.state.db.transaction(write=True)
