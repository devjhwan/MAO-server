"""MCP wrapper, orchestrator role, error mapping, config and tool registration."""

import anyio
import pytest

from mao_mcp.client import MaoClient, MaoError
from mao_mcp.config import ConfigError, Settings
from mao_mcp.core import OrchestratorCore, ToolFailure
from mao_mcp.server import ORCHESTRATOR_TOOLS, WORKER_TOOLS, ToolError, build_server


@pytest.fixture
def orch(server_url):
    o = OrchestratorCore(Settings(url=server_url, role="orchestrator", actor="boss"))
    yield o
    o.close()


def test_create_list_board(orch):
    out = orch.create_task("write parser", "coder", priority="HIGH",
                           input_files=["C:/src/a.py"], acceptance_criteria=["tests pass"])
    assert out == "Created TK-0001 TODO [HIGH] coder: write parser"
    out = orch.create_task("review parser", "reviewer", depends=["TK-0001"])
    assert out == "Created TK-0002 WAITING [HIGH via TK-0002] reviewer: review parser" or \
        out.startswith("Created TK-0002 WAITING")

    listing = orch.list_tasks()
    assert listing.splitlines()[0] == "TK-0001 TODO [HIGH] coder: write parser"
    assert len(listing.splitlines()) == 2
    assert orch.list_tasks(assignee="reviewer").startswith("TK-0002 WAITING")
    assert orch.list_tasks(status="DONE") == "(no tasks)"

    board = orch.get_board().splitlines()
    assert board[board.index("TODO (1)") + 1] == "  TK-0001 [HIGH] coder: write parser"
    assert "WAITING (1)" in board and "DONE (0)" in board


def test_inherited_priority_shown(orch):
    orch.create_task("ship", "coder", priority="CRITICAL")
    orch.create_task("prereq", "coder", priority="LOW")
    orch.update_task("TK-0001", depends=["TK-0002"])
    assert "TK-0002 TODO [CRITICAL via TK-0001] coder: prereq" in orch.list_tasks()


def test_get_task_update_change_status_history_events(orch):
    orch.create_task("a", "coder")
    detail = orch.get_task("TK-0001")
    assert '"version": 1' in detail and "lease_id" not in detail

    assert "(version 2)" in orch.update_task("TK-0001", context="more", expected_version=1)
    with pytest.raises(ToolFailure) as e:
        orch.update_task("TK-0001", goal="b", expected_version=1)
    assert e.value.code == "VERSION_CONFLICT"

    assert orch.change_status("TK-0001", "IN_PROGRESS").startswith("TK-0001 IN_PROGRESS")
    assert orch.change_status("TK-0001", "TODO", assignee="other").startswith("TK-0001 TODO [MEDIUM] other")

    hist = orch.task_history("TK-0001").splitlines()
    assert "created by boss" in hist[0]
    assert any("status IN_PROGRESS->TODO" in line for line in hist)

    ev = orch.events().splitlines()
    assert ev[-1].startswith("next: events(after=")
    last = int(ev[-1].split("after=")[1].rstrip(")"))
    assert orch.events(after=last) == f"(no events after {last})"
    assert len(orch.events(limit=1).splitlines()) == 2


def test_update_task_rejects_unknown_or_empty(orch):
    orch.create_task("a", "coder")
    with pytest.raises(ToolFailure):
        orch.update_task("TK-0001", status="DONE")
    with pytest.raises(ToolFailure):
        orch.update_task("TK-0001")


# ---------- error mapping ----------

def test_error_mapping_includes_code_message_pending(orch):
    orch.create_task("a", "coder")
    orch.create_task("b", "coder", depends=["TK-0001"])
    with pytest.raises(ToolFailure) as e:
        orch.change_status("TK-0002", "IN_PROGRESS")
    assert e.value.code == "DEPENDENCIES_NOT_DONE"
    assert e.value.text.startswith("ERROR DEPENDENCIES_NOT_DONE: ")
    assert "pending: TK-0001" in e.value.text

    with pytest.raises(ToolFailure) as e:
        orch.get_task("TK-9999")
    assert e.value.code == "TASK_NOT_FOUND"
    assert e.value.text == "ERROR TASK_NOT_FOUND: task TK-9999 not found"

    with pytest.raises(ToolFailure) as e:
        orch.create_task("x\ny", "coder")
    assert e.value.code == "VALIDATION_ERROR" and "goal" in e.value.text


def test_unreachable_server_is_an_error_result():
    o = OrchestratorCore(Settings(url="http://127.0.0.1:1", role="orchestrator"))
    with pytest.raises(ToolFailure) as e:
        o.get_board()
    assert e.value.code == "UNREACHABLE"
    o.close()


def test_maoerror_from_non_json_response():
    import httpx
    e = MaoError.from_response(httpx.Response(502, text="Bad Gateway"))
    assert e.code == "HTTP_502" and e.transient


def test_token_header_sent(server_url):
    c = MaoClient(Settings(url=server_url, actor="a", token="secret"))
    assert c._http.headers["Authorization"] == "Bearer secret"
    assert c._http.headers["X-Actor"] == "a"
    c.close()


# ---------- config ----------

def test_settings_from_env():
    s = Settings.from_env({"MAO_ASSIGNEE": "coder"})
    assert (s.url, s.role, s.assignee, s.actor, s.lease_seconds, s.token) == (
        "http://127.0.0.1:8000", "worker", "coder", "coder", 300, None)
    s = Settings.from_env({"MAO_ROLE": "orchestrator", "MAO_URL": "http://h:9/"})
    assert s.url == "http://h:9" and s.assignee is None and s.actor == "orchestrator"
    s = Settings.from_env({"MAO_ASSIGNEE": "c", "MAO_ACTOR": "c-7", "MAO_LEASE_SECONDS": "60", "MAO_TOKEN": "t"})
    assert (s.actor, s.lease_seconds, s.token) == ("c-7", 60, "t")
    for env in ({}, {"MAO_ROLE": "boss"}, {"MAO_ASSIGNEE": "c", "MAO_LEASE_SECONDS": "5"},
                {"MAO_ASSIGNEE": "c", "MAO_LEASE_SECONDS": "x"}):
        with pytest.raises(ConfigError):
            Settings.from_env(env)


# ---------- MCP registration ----------

def _tool_names(settings):
    server, core = build_server(settings)
    return {t.name for t in anyio.run(server.list_tools)}, server, core


def test_tools_listed_per_role(server_url):
    names, _, core = _tool_names(Settings(url=server_url, role="worker", assignee="coder"))
    assert names == set(WORKER_TOOLS)
    core.close()
    names, _, core = _tool_names(Settings(url=server_url, role="orchestrator"))
    assert names == set(ORCHESTRATOR_TOOLS)
    core.close()


def test_tool_call_through_mcp(server_url):
    server, core = build_server(Settings(url=server_url, role="orchestrator"))

    async def go():
        ok = await server.call_tool("create_task", {"goal": "g", "assignee": "coder"})
        with pytest.raises(ToolError) as e:
            await server.call_tool("get_task", {"task_id": "TK-9999"})
        return ok, str(e.value)

    ok, err = anyio.run(go)
    text = ok.content[0].text if hasattr(ok, "content") else str(ok)
    assert "Created TK-0001" in text
    assert "ERROR " in err and "Traceback" not in err
    core.close()


def test_orchestrator_review_controls(orch):
    orch.create_task("write parser", "coder", reviewer="reviewer")
    orch.create_task("other", "coder")
    assert orch.list_tasks(reviewer="reviewer").startswith("TK-0001 TODO")
    assert len(orch.list_tasks(reviewer="reviewer").splitlines()) == 1
    assert "REVIEW (0)" in orch.get_board()

    orch.change_status("TK-0001", "IN_PROGRESS")
    assert orch.change_status("TK-0001", "DONE").startswith("TK-0001 REVIEW")
    out = orch.change_status("TK-0001", "TODO", review_notes="needs tests")
    assert out.startswith("TK-0001 TODO")
    assert '"review_notes": "needs tests"' in orch.get_task("TK-0001")

    orch.update_task("TK-0002", reviewer="qa")
    assert '"reviewer": "qa"' in orch.get_task("TK-0002")


def test_rejected_count_in_task_lines(orch):
    orch.create_task("write parser", "coder", reviewer="reviewer")
    assert "rejected" not in orch.list_tasks()
    orch.change_status("TK-0001", "IN_PROGRESS")
    orch.change_status("TK-0001", "DONE")
    orch.change_status("TK-0001", "TODO", review_notes="needs tests")
    assert orch.list_tasks() == "TK-0001 TODO [MEDIUM] coder: write parser (rejected 1x)"
    assert "coder: write parser (rejected 1x)" in orch.get_board()
