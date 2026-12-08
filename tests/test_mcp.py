import json

import pytest

JOB = {"project_id": "lab", "title": "Add divide", "request": "r", "criteria": ["c"]}


@pytest.fixture
def rpc(client):
    def call(method, **params):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
        assert r.status_code == 200 and r.json()["id"] == 7
        return r.json()
    return call


@pytest.fixture
def tool(rpc):
    def call(name, **arguments):
        result = rpc("tools/call", name=name, arguments=arguments)["result"]
        text = result["content"][0]["text"]
        return text if result.get("isError") else json.loads(text)
    return call


@pytest.mark.parametrize("asked, got", [("2025-03-26", "2025-03-26"), ("1999-01-01", "2025-06-18")])
def test_initialize(rpc, client, asked, got):
    result = rpc("initialize", protocolVersion=asked)["result"]
    assert result["protocolVersion"] == got and "tools" in result["capabilities"]
    r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""
    assert client.get("/mcp").status_code == 405  # no server-sent stream


def test_tools_are_described(rpc):
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    assert set(tools) == {"list_projects", "register_job", "search_jobs", "get_job", "cancel_job", "retry_job"}
    assert set(tools["register_job"]["inputSchema"]["required"]) == {"project_id", "title", "request", "criteria"}


def test_hand_over_work(tool, lab):
    assert tool("list_projects")[0]["id"] == "lab"
    job_id = tool("register_job", **JOB)["id"]
    assert tool("search_jobs", q="divide")[0]["id"] == job_id
    assert tool("cancel_job", job_id=job_id)["state"] == "cancelled"
    assert tool("retry_job", job_id=job_id)["state"] == "queued"
    assert [e["type"] for e in tool("get_job", job_id=job_id)["events"]] == ["queued", "cancelled", "queued"]


def test_mistakes_are_explained(tool, rpc, lab):
    assert "job 9 not found" in tool("get_job", job_id=9)
    assert "criteria" in tool("register_job", **{**JOB, "criteria": []})
    assert rpc("tools/call", name="nope")["error"]["code"] == -32602
    assert rpc("nope")["error"]["code"] == -32601
