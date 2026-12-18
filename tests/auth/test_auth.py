import pytest

from board.core import config
from board.main import create_app


def make(client, scope):
    r = client.post("/auth/tokens", json={"name": scope, "scope": scope})
    assert r.status_code == 201
    return r.json()


def as_(token):
    return {"Authorization": f"Bearer {token}"}


JOB = {"project_id": "lab", "title": "t", "request": "r", "criteria": ["c"]}


@pytest.mark.parametrize("scope, get_jobs, post_job, call_mcp, post_project, list_tokens", [
    ("read", 200, 403, 403, 403, 403),
    ("write", 200, 201, 200, 403, 403),
    ("admin", 200, 201, 200, 400, 200),
])
def test_scopes(client, lab, scope, get_jobs, post_job, call_mcp, post_project, list_tokens):
    h = as_(make(client, scope)["token"])
    assert client.get("/jobs", headers=h).status_code == get_jobs
    assert client.post("/jobs", json=JOB, headers=h).status_code == post_job
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h).status_code == call_mcp
    assert client.post("/projects", json={}, headers=h).status_code == post_project
    assert client.patch("/projects/lab", json={"name": 1}, headers=h).status_code == post_project
    assert client.get("/auth/tokens", headers=h).status_code == list_tokens


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer wrong", "Basic abc"])
@pytest.mark.parametrize("path", ["/jobs", "/projects", "/auth/tokens", "/nowhere"])
def test_nothing_without_a_valid_token(client, header, path):
    assert client.get(path, headers={"Authorization": header}).status_code == 401


def test_health_is_public(client):
    assert client.get("/health", headers={"Authorization": ""}).status_code == 200


def test_revoked_token_stops_working_and_secrets_are_not_listed(client):
    t = make(client, "read")
    assert client.delete(f"/auth/tokens/{t['id']}").status_code == 204
    assert client.get("/jobs", headers=as_(t["token"])).status_code == 401
    listed = client.get("/auth/tokens").text
    assert t["token"] not in listed and "hash" not in listed
    assert client.post("/auth/tokens", json={"name": "read", "scope": "read"}).status_code == 409


def test_history_names_the_token(client, add, job):
    h = as_(make(client, "write")["token"])
    job_id = add()
    client.post(f"/jobs/{job_id}/cancel", headers=h)
    assert [e["actor"] for e in job(job_id)["events"]] == ["admin-env", "write"]


@pytest.mark.parametrize("token", [None, "short"])
def test_server_refuses_to_start_without_an_admin(tmp_path, monkeypatch, token):
    monkeypatch.setattr(config, "ADMIN_TOKEN", token)
    with pytest.raises(RuntimeError, match="MAO_ADMIN_TOKEN"):
        create_app(tmp_path / "x.db")


def test_no_token_is_named_system(client):
    r = client.post("/auth/tokens", json={"name": " system ", "scope": "read"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_REQUEST"
    assert client.get("/auth/tokens").json() == []
    assert client.post("/auth/tokens", json={"name": "system-2", "scope": "read"}).status_code == 201
