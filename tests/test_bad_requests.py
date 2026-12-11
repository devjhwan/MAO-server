import pytest


@pytest.mark.parametrize("method, path, kwargs, message", [
    ("get", "/jobs/abc", {}, "path.job_id: Input should be a valid integer, unable to parse string as an integer"),
    ("get", "/jobs", {"params": {"limit": "x"}}, "query.limit: Input should be a valid integer, unable to parse string as an integer"),
    ("post", "/projects", {"json": {"id": "o", "name": "O", "repo": "a/b"}}, "body.routine_id: Field required"),
    ("post", "/jobs/1/notes", {"json": {"kind": "bug", "label": "real"}}, "body.text: Field required"),
])
def test_unreadable_requests_are_answered_400(client, add, method, path, kwargs, message):
    add()
    r = getattr(client, method)(path, **kwargs)
    assert r.status_code == 400
    assert r.json() == {"error": {"code": "INVALID_REQUEST", "message": message}}
