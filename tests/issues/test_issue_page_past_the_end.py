"""A page past the end of the issue list is an empty page (200), however far past the end it is."""

import json

import pytest


@pytest.fixture
def one_issue(client, lab):
    r = client.post("/issues", json={"project_ids": ["lab"], "title": "Slow search", "body": "It takes seconds"})
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("query", ["page=461168601842738792", "page=9223372036854775807", "page=99999999999999999999",
                                   "page=1000000000000000000&size=100"])
def test_a_far_page_is_empty_over_rest(client, one_issue, query):
    r = client.get(f"/issues?{query}")
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["contents"], got["content_length"], got["total_length"], got["total_pages"]) == ([], 0, 1, 1)


def test_a_far_page_is_empty_over_mcp(client, one_issue):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                  "params": {"name": "list_issues", "arguments": {"page": 9223372036854775807}}})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"])["contents"] == []
