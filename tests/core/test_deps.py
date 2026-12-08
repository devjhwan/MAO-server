"""Request transactions (board/core/deps.py)."""

from types import SimpleNamespace

import pytest

from board.core.deps import read, write
from board.core.errors import ApiError


def test_failed_write_leaves_no_changes(client):
    request = SimpleNamespace(app=client.app)
    with pytest.raises(ApiError, match="boom"):
        with write(request) as conn:
            conn.execute("INSERT INTO counters (name, value) VALUES ('probe', 1)")
            raise ApiError(409, "PROBE", "boom")
    with read(request) as conn:
        assert conn.execute("SELECT COUNT(*) FROM counters WHERE name = 'probe'").fetchone()[0] == 0
