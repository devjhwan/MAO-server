import hashlib

import pytest

from board.core import etag
from board.core.errors import ApiError


def _tag(body: bytes) -> str:
    return f'"{hashlib.sha256(body).hexdigest()}"'


@pytest.mark.parametrize("path", ["/health", "/projects", "/issues", "/jobs", "/jobs/1", "/issues/1", "/jobs/999"])
def test_every_get_has_a_strong_body_hash_etag(client, lab, add, path):
    add()
    client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b"})
    r = client.get(path)
    assert r.headers["etag"] == _tag(r.content) and not r.headers["etag"].startswith("W/")
    assert int(r.headers["content-length"]) == len(r.content)


def test_matching_if_none_match_is_304_without_body(client, lab, add):
    add()
    tag = client.get("/jobs/1").headers["etag"]
    for header in (tag, f"W/{tag}", f'"other", {tag}', "*"):
        r = client.get("/jobs/1", headers={"If-None-Match": header})
        assert (r.status_code, r.content, r.headers["etag"]) == (304, b"", tag)
    r = client.get("/jobs/1", headers={"If-None-Match": '"other"'})
    assert r.status_code == 200 and r.headers["etag"] == tag and r.json()["id"] == 1


def test_a_changed_body_changes_the_etag(client, lab, add):
    add()
    before = client.get("/jobs/1").headers["etag"]
    client.patch("/jobs/1", json={"request": "Something else"})
    r = client.get("/jobs/1", headers={"If-None-Match": before})
    assert r.status_code == 200 and r.headers["etag"] != before


def test_errors_are_not_304(client):
    tag = client.get("/jobs/999").headers["etag"]
    assert client.get("/jobs/999", headers={"If-None-Match": tag}).status_code == 404


def test_other_methods_have_no_etag(client, lab):
    assert "etag" not in client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b"}).headers


def _patches(client, lab, add):
    add()
    client.post("/issues", json={"project_ids": ["lab"], "title": "t", "body": "b"})
    return [
        ("/jobs/1", {"request": "New request"}, lambda: client.get("/jobs/1").headers["etag"],
         lambda: client.get("/jobs/1").json()["request"], "New request"),
        ("/issues/1", {"body": "New body"}, lambda: client.get("/issues/1").headers["etag"],
         lambda: client.get("/issues/1").json()["body"], "New body"),
        ("/projects/lab", {"name": "New name"}, lambda: etag.of(client.get("/projects").json()[0]),
         lambda: client.get("/projects").json()[0]["name"], "New name"),
    ]


@pytest.mark.parametrize("weak", ["", "W/"])
def test_if_match_that_matches_changes(client, lab, add, weak):
    for path, body, current, read, new in _patches(client, lab, add):
        r = client.patch(path, json=body, headers={"If-Match": weak + current()})
        assert r.status_code == 200, (path, r.text)
        assert read() == new


def test_if_match_that_does_not_match_is_412_and_changes_nothing(client, lab, add):
    for path, body, current, read, new in _patches(client, lab, add):
        before, tag = read(), current()
        for stale in ('"stale"', 'W/"stale"'):
            r = client.patch(path, json=body, headers={"If-Match": stale})
            assert r.status_code == 412 and r.json()["error"]["code"] == "PRECONDITION_FAILED", (path, stale)
        assert (read(), current()) == (before, tag)


def test_without_if_match_nothing_changes_in_behaviour(client, lab, add):
    for path, body, current, read, new in _patches(client, lab, add):
        assert client.patch(path, json=body).status_code == 200 and read() == new


def test_if_match_on_a_missing_item_is_404(client, lab):
    for path, body in (("/jobs/9", {"request": "r"}), ("/issues/9", {"title": "t"}), ("/projects/nope", {"name": "n"})):
        assert client.patch(path, json=body, headers={"If-Match": '"x"'}).status_code == 404


@pytest.mark.parametrize("header, tag, result", [
    (None, '"a"', True), ('"a"', '"a"', False), ('W/"a"', '"a"', False), ('"b", "a"', '"a"', False),
    ("*", '"a"', False), ('"b"', '"a"', True),
])
def test_none_match(header, tag, result):
    assert etag.none_match(header, tag) is result


def test_check_match():
    content = {"a": "ü"}
    etag.check_match(None, content)
    etag.check_match("*", content)
    etag.check_match(f'"x", {etag.of(content)}', content)
    etag.check_match(f"W/{etag.of(content)}", content)
    for stale in ('"x"', 'W/"x"'):
        with pytest.raises(ApiError) as e:
            etag.check_match(stale, content)
        assert e.value.status_code == 412
