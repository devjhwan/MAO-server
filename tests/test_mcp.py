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


def test_list_projects_gives_the_description(client, tool, lab):
    client.patch("/projects/lab", json={"description": "Line one\nLine two"})
    assert tool("list_projects")[0]["description"] == "Line one\nLine two"


def test_tools_are_described(rpc):
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    assert set(tools) == {"list_projects", "register_job", "request_revision", "amend_job", "search_jobs", "get_job", "cancel_job",
                          "retry_job", "retry_qa_check", "judge_qa_test", "record_resume", "add_note", "add_grade", "record_usage", "job_results", "create_issue", "list_issues",
                          "get_issue", "update_issue", "close_issue", "reopen_issue", "set_job_issue", "get_stats"}
    assert set(tools["register_job"]["inputSchema"]["required"]) == {"project_id", "title", "request", "criteria"}
    assert set(tools["request_revision"]["inputSchema"]["required"]) == {"job_id", "change", "criteria"}
    assert "issue_id" in tools["register_job"]["inputSchema"]["properties"]
    assert "failures[].test" in tools["add_note"]["inputSchema"]["properties"]["test"]["description"]
    assert "first qa.yml check" in tools["add_note"]["description"]
    assert set(tools["amend_job"]["inputSchema"]["required"]) == {"job_id"}
    assert "keeps the old text" in tools["amend_job"]["description"] and "send_message" in tools["amend_job"]["description"]
    assert set(tools["set_job_issue"]["inputSchema"]["required"]) == {"job_id", "issue_id"}
    assert set(tools["retry_qa_check"]["inputSchema"]["required"]) == {"job_id"}
    assert "reason" in tools["retry_qa_check"]["inputSchema"]["properties"]
    assert set(tools["judge_qa_test"]["inputSchema"]["required"]) == {"job_id", "wrong", "reason"}


def test_jobs_have_a_summary(rpc, tool, lab):
    schemas = {t["name"]: t["inputSchema"] for t in rpc("tools/list")["result"]["tools"]}
    for name in ("register_job", "amend_job"):
        assert "not sent to sessions" in schemas[name]["properties"]["summary"]["description"]
    assert "summary" not in schemas["register_job"]["required"]
    job_id = tool("register_job", **JOB, summary="요약\n둘째 줄")["id"]
    assert tool("get_job", job_id=job_id)["summary"] == "요약\n둘째 줄"
    assert [j["summary"] for j in tool("search_jobs")["contents"]] == ["요약\n둘째 줄"]
    assert tool("amend_job", job_id=job_id, summary="")["summary"] == ""
    assert tool("register_job", **JOB)["summary"] == ""
    assert "summary" in tool("register_job", **JOB, summary="x" * 1001)


def test_jobs_have_a_stage(tool, lab):
    job_id = tool("register_job", **JOB)["id"]
    assert tool("get_job", job_id=job_id)["stage"] == "implement"
    assert [j["stage"] for j in tool("search_jobs")["contents"]] == ["implement"]
    assert tool("cancel_job", job_id=job_id)["stage"] == "implement"


def test_search_jobs_by_issue(tool, lab):
    issue_id = tool("create_issue", project_ids=["lab"], title="T", body="B")["id"]
    job_id = tool("register_job", **JOB, issue_id=issue_id)["id"]
    tool("register_job", **JOB)
    assert [j["id"] for j in tool("search_jobs", issue_id=issue_id)["contents"]] == [job_id]
    assert tool("search_jobs", issue_id=issue_id + 1)["contents"] == [] and "issue_id" in tool("search_jobs", issue_id="x")


def test_hand_over_work(tool, lab):
    project, = tool("list_projects")
    assert (project["id"], project["description"]) == ("lab", "")
    job_id = tool("register_job", **JOB)["id"]
    page = tool("search_jobs", q="divide", page=1, size=1)
    assert [j["id"] for j in page["contents"]] == [job_id] and (page["total_length"], page["total_pages"]) == (1, 1)
    assert "limit" in tool("search_jobs", limit=1) and "size" in tool("search_jobs", size=101)
    assert tool("cancel_job", job_id=job_id)["state"] == "cancelled"
    assert tool("retry_job", job_id=job_id)["state"] == "queued"
    assert "not stopped by a qa.yml check that ended in an error" in tool("retry_qa_check", job_id=job_id)
    assert "no failed qa.yml check on its head to judge" in tool("judge_qa_test", job_id=job_id, wrong=True, reason="r")
    assert [e["action"] for e in tool("get_job", job_id=job_id)["events"]] == ["queued", "cancelled", "queued"]


def test_request_a_revision(tool, client, lab):
    job_id = tool("register_job", **JOB)["id"]
    assert "only work on staging can be revised" in tool("request_revision", job_id=job_id, change="x", criteria=["c"])
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute("UPDATE jobs SET state = 'staged' WHERE id = ?", (job_id,))
    new = tool("request_revision", job_id=job_id, change="Return a float", criteria=["divide(1, 2) == 0.5"])
    assert new["revises"] == job_id and new["request"].startswith("Return a float")
    assert tool("get_job", job_id=job_id)["revised_by"] == [new["id"]]


def test_amend_a_job(tool, lab):
    job_id = tool("register_job", **JOB)["id"]
    amended = tool("amend_job", job_id=job_id, criteria=["divide(1, 2) == 0.5"])
    assert (amended["request"], amended["criteria"], amended["state"]) == ("r", ["divide(1, 2) == 0.5"], "queued")
    assert "give request, criteria, summary or several of them" in tool("amend_job", job_id=job_id)
    assert "criteria" in tool("amend_job", job_id=job_id, criteria=[])
    assert "job 9 not found" in tool("amend_job", job_id=9, request="x")
    tool("cancel_job", job_id=job_id)
    assert "only a job not yet on staging can be amended" in tool("amend_job", job_id=job_id, request="x")


def test_measure(tool, lab):
    job_id = tool("register_job", **JOB)["id"]
    assert tool("cancel_job", job_id=job_id, reason="not needed")["detail"] == "not needed"
    note = tool("add_note", job_id=job_id, kind="hidden_tests", label="reviewed", text="abc123 of mao-hidden-tests")
    assert note["kind"] == "hidden_tests"
    row, = tool("job_results", project_id="lab")
    assert row["interventions"]["cancelled"] == 1 and row["notes"][0]["label"] == "reviewed"
    assert "is labelled one of" in tool("add_note", job_id=job_id, kind="verdict", label="nope", text="x")
    assert "only a verdict note names a test" in tool("add_note", job_id=job_id, kind="bug", label="person", text="x",
                                                      test="t")


def test_stats(tool, lab, clock):
    tool("register_job", **JOB)
    stats = tool("get_stats", unit="week", project_id="lab")
    assert (stats["unit"], stats["project_id"], len(stats["buckets"])) == ("week", "lab", 12)
    assert stats["buckets"][-1]["jobs"]["registered"] == stats["totals"]["jobs"]["registered"] == 1
    assert "project nope not found" in tool("get_stats", unit="day", project_id="nope")
    assert "unit" in tool("get_stats", unit="year")


def test_mistakes_are_explained(tool, rpc, lab):
    assert "job 9 not found" in tool("get_job", job_id=9)
    assert "criteria" in tool("register_job", **{**JOB, "criteria": []})
    assert rpc("tools/call", name="nope")["error"]["code"] == -32602
    assert rpc("nope")["error"]["code"] == -32601


def test_issues(tool, lab):
    issue = tool("create_issue", project_ids=["lab"], title="Slow search", body="Search takes seconds")
    assert issue["state"] == "open"
    job_id = tool("register_job", **JOB, issue_id=issue["id"])["id"]
    assert tool("get_job", job_id=job_id)["issue_id"] == issue["id"]
    assert "is queued" in tool("close_issue", issue_id=issue["id"], reason="done")
    assert tool("set_job_issue", job_id=job_id, issue_id=None)["issue_id"] is None
    assert tool("update_issue", issue_id=issue["id"], title="Faster search")["body"] == "Search takes seconds"
    assert tool("close_issue", issue_id=issue["id"], reason="dropped")["close_reason"] == "dropped"
    assert tool("reopen_issue", issue_id=issue["id"])["state"] == "open"
    assert tool("set_job_issue", job_id=job_id, issue_id=issue["id"])["issue_id"] == issue["id"]
    assert tool("get_issue", issue_id=issue["id"])["jobs"] == [{"id": job_id, "title": JOB["title"], "state": "queued"}]
    page = tool("list_issues", q="FASTER", size=1)
    assert [i["id"] for i in page["contents"]] == [issue["id"]] and page["total_pages"] == 1
    assert "issue 9 not found" in tool("get_issue", issue_id=9)
    assert "size" in tool("list_issues", size=0)


def test_issue_tree(tool, rpc, lab):
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    for name in ("create_issue", "update_issue"):
        assert "parent_id" in tools[name]["inputSchema"]["properties"]
    assert {"parent_id", "top_level"} <= set(tools["list_issues"]["inputSchema"]["properties"])
    top = tool("create_issue", project_ids=["lab"], title="Search", body="All of search")
    child = tool("create_issue", project_ids=["lab"], title="Index", body="Build an index", parent_id=top["id"])
    assert child["parent_id"] == top["id"]
    assert tool("get_issue", issue_id=top["id"])["children"] == [{"id": child["id"], "title": "Index", "state": "open"}]
    assert [i["id"] for i in tool("list_issues", parent_id=top["id"])["contents"]] == [child["id"]]
    assert [i["id"] for i in tool("list_issues", top_level=True)["contents"]] == [top["id"]]
    assert f"child issue {child['id']}" in tool("close_issue", issue_id=top["id"], reason="dropped")
    assert "same issue" in tool("update_issue", issue_id=top["id"], parent_id=top["id"])
    assert tool("update_issue", issue_id=child["id"], parent_id=None)["parent_id"] is None


def test_single_item_reads_carry_the_http_etag(tool, client, lab):
    job_id = tool("register_job", **JOB)["id"]
    issue_id = tool("create_issue", project_ids=["lab"], title="t", body="b")["id"]
    job, issue = tool("get_job", job_id=job_id), tool("get_issue", issue_id=issue_id)
    assert job.pop("etag") == client.get(f"/jobs/{job_id}").headers["etag"] and "etag" not in client.get(f"/jobs/{job_id}").json()
    assert issue.pop("etag") == client.get(f"/issues/{issue_id}").headers["etag"]


def test_update_tools_take_if_match(tool, rpc, lab):
    job_id = tool("register_job", **JOB)["id"]
    issue_id = tool("create_issue", project_ids=["lab"], title="t", body="b")["id"]
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    for name in ("amend_job", "update_issue"):
        assert "if_match" in tools[name]["inputSchema"]["properties"]
        assert "if_match" not in tools[name]["inputSchema"].get("required", [])

    stale = tool("get_issue", issue_id=issue_id)["etag"]
    assert tool("update_issue", issue_id=issue_id, body="b\nmine", if_match=stale)["body"] == "b\nmine"
    refused = tool("update_issue", issue_id=issue_id, body="b\ntheirs", if_match=stale)
    assert "does not match" in refused and tool("get_issue", issue_id=issue_id)["body"] == "b\nmine"
    assert tool("update_issue", issue_id=issue_id, title="no check")["title"] == "no check"

    stale = tool("get_job", job_id=job_id)["etag"]
    assert tool("amend_job", job_id=job_id, request="mine", if_match=stale)["request"] == "mine"
    assert "does not match" in tool("amend_job", job_id=job_id, request="theirs", if_match=stale)
    assert tool("get_job", job_id=job_id)["request"] == "mine"
    assert tool("amend_job", job_id=job_id, request="no check")["request"] == "no check"
