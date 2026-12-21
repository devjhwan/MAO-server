"""An integer id SQLite cannot store (2^63 or more) is answered like an id that does not exist."""

import pytest

from board.core.db import Database, row_by_id

BIG = [2**63, 2**64, 10**30]
SHA = "a" * 40
USAGE = {"input_tokens": 1, "output_tokens": 1, "cache_write_tokens": 0, "cache_read_tokens": 0, "cost_usd": 0.1}

PATH_ROUTES = [  # method, path with {id}, body
    ("get", "/jobs/{id}", None),
    ("patch", "/jobs/{id}", {"request": "Other"}),
    ("post", "/jobs/{id}/cancel", None),
    ("post", "/jobs/{id}/retry", None),
    ("post", "/jobs/{id}/qa-check/retry", None),
    ("post", "/jobs/{id}/qa-test/judge", {"wrong": True, "reason": "wrong test"}),
    ("post", "/jobs/{id}/revise", {"change": "Change it", "criteria": ["it changed"]}),
    ("put", "/jobs/{id}/issue", {"issue_id": None}),
    ("post", "/jobs/{id}/notes", {"kind": "bug", "label": "person", "text": "broke"}),
    ("post", "/jobs/{id}/grades", {"code": "single", "commit_sha": SHA, "tests_commit": SHA, "passed": 1, "failed": 0}),
    ("put", "/runs/{id}/usage", USAGE),
    ("get", "/issues/{id}", None),
    ("patch", "/issues/{id}", {"title": "Other"}),
    ("post", "/issues/{id}/close", {"reason": "done"}),
    ("post", "/issues/{id}/reopen", None),
]


def _answer(client, method, path, body):
    r = client.request(method.upper(), path, json=body)
    return r.status_code, r.json()["error"]["code"]


@pytest.mark.parametrize("method, path, body", PATH_ROUTES)
def test_a_path_id_out_of_range_is_missing(client, add, method, path, body):
    add()
    missing = _answer(client, method, path.format(id=999), body)
    assert missing[0] == 404
    for id_ in [*BIG, 2**63 - 1, 0, -1]:
        assert _answer(client, method, path.format(id=id_), body) == missing, id_


def test_a_non_integer_path_id_is_still_400(client):
    assert _answer(client, "get", f"/jobs/{2**63}x", None) == (400, "INVALID_REQUEST")


@pytest.mark.parametrize("method, path, body", [
    ("post", "/jobs", {"project_id": "lab", "title": "T", "request": "R", "criteria": ["c"], "issue_id": "{id}"}),
    ("post", "/jobs", {"project_id": "lab", "title": "T", "request": "R", "criteria": ["c"], "depends": ["{id}"]}),
    ("put", "/jobs/1/issue", {"issue_id": "{id}"}),
    ("post", "/issues", {"project_ids": ["lab"], "title": "T", "body": "B", "parent_id": "{id}"}),
    ("post", "/jobs/1/notes", {"kind": "verdict", "label": "real", "text": "it was", "run_id": "{id}"}),
])
def test_a_body_id_out_of_range_is_missing(client, add, method, path, body):
    add()

    def answer(id_):
        filled = {k: id_ if v == "{id}" else [id_] if v == ["{id}"] else v for k, v in body.items()}
        return _answer(client, method, path, filled)

    missing = answer(999)
    assert missing[0] == 404
    for id_ in [*BIG, 2**63 - 1, 0, -1]:
        assert answer(id_) == missing, id_


def test_row_by_id(tmp_path):
    with Database(tmp_path / "a.db").transaction(write=True) as conn:
        conn.execute("INSERT INTO issues (id, project_ids, title, body, state, created_at, updated_at)"
                     " VALUES (?, '[\"p\"]', 'T', 'B', 'open', 'now', 'now')", (2**63 - 1,))
        assert row_by_id(conn, "issues", 2**63 - 1)["title"] == "T"
        for id_ in (2**63, -2**63 - 1, 1):
            assert row_by_id(conn, "issues", id_) is None
