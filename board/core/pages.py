"""Lists answered a page at a time: newest first, with the counts to page through the rest."""

import math
import re
import sqlite3
from collections.abc import Callable
from typing import Annotated

from pydantic import BeforeValidator, Field

from board.core.models import Strict


def _integer(value: object) -> object:
    # Query strings arrive as text; "1.0", "abc" and true are not counts.
    if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"-?\d+", value))):
        raise ValueError("must be an integer")
    return value


class PageQuery(Strict):
    page: Annotated[int, BeforeValidator(_integer), Field(ge=1)] = 1
    size: Annotated[int, BeforeValidator(_integer), Field(ge=1, le=100)] = 20


def page(conn: sqlite3.Connection, table: str, where: str, params: list, query: PageQuery,
         row: Callable[[sqlite3.Row], dict]) -> dict:
    """One page of the rows of `table` that match `where`, newest (highest id) first."""
    total = conn.execute(f"SELECT COUNT(*) FROM {table} {where}", params).fetchone()[0]
    offset = (query.page - 1) * query.size
    contents = [] if offset >= total else [  # a far page's offset may not fit in an SQLite integer
        row(r) for r in conn.execute(f"SELECT * FROM {table} {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                                     [*params, query.size, offset])]
    return {"contents": contents, "page": query.page, "size": query.size, "content_length": len(contents),
            "total_length": total, "total_pages": math.ceil(total / query.size)}
