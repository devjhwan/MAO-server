"""Bearer-token auth (docs/design/deploy.md 5.2-5.4): MAO_AUTH, MAO_ADMIN_TOKEN, scopes,
and token kinds (docs/design/workflow-model.md 10)."""

import importlib.util
import sqlite3

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from board.auth import context, service
from board.core import config
from board.core.db import Database
from board.main import create_app
from helpers import CRITERIA, WF, make_wf

ADMIN_ENV = "a" * 32


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def add_token(db_path, name, scope, kind="agent"):
    with Database(db_path).transaction(write=True) as conn:
        return service.create_token(conn, name, scope, kind)


def token_row(db_path, token_id):
    with Database(db_path).transaction() as conn:
        return dict(conn.execute("SELECT * FROM api_tokens WHERE id = ?", (token_id,)).fetchone())


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN_ENV)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "auth.db"


@pytest.fixture
def app(auth_on, db_path):
    app = create_app(db_path)

    @app.get("/_principal")
    def _principal(request: Request):  # test-only route: what the endpoint sees
        p = context.current()
        state = getattr(request.state, "principal", None)
        return {"ctx": p and [p.name, p.scope, p.kind], "state": state and [state.name, state.scope, state.kind]}

    return app


@pytest.fixture
def tokens(db_path, app):
    return {scope: add_token(db_path, f"t-{scope}", scope) for scope in service.SCOPES}


@pytest.fixture
def api(app):
    with TestClient(app) as c:
        yield c


def assert_error(r, status, code, message):
    assert r.status_code == status, r.text
    assert r.json() == {"error": {"code": code, "message": message}}
    if status == 401 or status == 403:
        assert r.headers["www-authenticate"] == "Bearer"


# --- MAO_AUTH=off (default) ------------------------------------------------


def test_defaults_are_off(monkeypatch):
    monkeypatch.delenv("MAO_AUTH", raising=False)
    monkeypatch.setenv("MAO_ADMIN_TOKEN", "")
    spec = importlib.util.spec_from_file_location("fresh_config", config.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    assert (fresh.AUTH, fresh.ADMIN_TOKEN) == ("off", None)
    assert service.check_settings("off", None) is False


def test_off_ignores_authorization_header(client):
    for headers in ({}, bearer("bogus"), {"Authorization": "Basic xyz"}):
        assert client.post("/workflows", json=WF, headers=headers).status_code == 201
        assert client.get("/workflows", headers=headers).status_code == 200


def test_off_principal_is_none(client):
    @client.app.get("/_principal")
    def _principal():  # test-only route: what the endpoint sees
        return {"ctx": context.current()}

    r = client.get("/_principal", headers=bearer("bogus"))
    assert r.json() == {"ctx": None}
    assert "WWW-Authenticate" not in r.headers


# --- public paths -----------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/docs", "/redoc", "/openapi.json"])
def test_public_paths_need_no_token(api, path):
    assert api.get(path).status_code == 200


def test_options_is_public(api):
    assert api.options("/workflows").status_code == 405  # routed past auth; no OPTIONS handler without CORS


# --- 401 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}, {"Authorization": "Bearer a b"}],
)
def test_missing_or_malformed_token_is_401(api, headers):
    assert_error(api.get("/workflows", headers=headers), 401, "UNAUTHORIZED", "missing bearer token")


def test_unknown_token_is_401(api, tokens):
    assert_error(api.get("/workflows", headers=bearer("mao_nope")), 401, "UNAUTHORIZED", "invalid token")


def test_revoked_token_is_401(api, db_path, tokens):
    token_id, token = tokens["write"]
    assert api.get("/workflows", headers=bearer(token)).status_code == 200
    with Database(db_path).transaction(write=True) as conn:
        assert service.revoke_token(conn, token_id) is True
        assert service.revoke_token(conn, token_id) is False
    assert_error(api.get("/workflows", headers=bearer(token)), 401, "UNAUTHORIZED", "invalid token")


# --- scopes -----------------------------------------------------------------


def test_read_scope_reads_but_cannot_write(api, tokens):
    read = bearer(tokens["read"][1])
    assert api.get("/workflows", headers=read).status_code == 200
    assert api.get("/requests", headers=read).status_code == 200
    assert_error(api.post("/workflows", json=WF, headers=read), 403, "FORBIDDEN", "needs scope write")


def test_write_scope_writes_workflows_but_not_tokens(api, tokens):
    write = bearer(tokens["write"][1])
    r = api.post("/workflows", json=WF, headers=write)
    assert r.status_code == 201
    assert api.patch(f"/workflows/{r.json()['id']}", json={"title": "changed"}, headers=write).status_code == 200
    assert_error(api.get("/auth/tokens", headers=write), 403, "FORBIDDEN", "needs scope admin")


def test_admin_scope_writes(api, tokens):
    admin = bearer(tokens["admin"][1])
    assert api.post("/workflows", json=WF, headers=admin).status_code == 201
    assert api.get("/auth/tokens", headers=admin).status_code == 200


def test_admin_env_token_works_and_is_human(api):
    admin = bearer(ADMIN_ENV)
    assert api.post("/workflows", json=WF, headers=admin).status_code == 201
    assert api.get("/_principal", headers=admin).json() == {
        "ctx": ["admin-env", "admin", "human"], "state": ["admin-env", "admin", "human"],
    }
    assert_error(api.get("/workflows", headers=bearer(ADMIN_ENV + "x")), 401, "UNAUTHORIZED", "invalid token")


@pytest.mark.parametrize(
    "method,path,scope",
    [
        ("GET", "/workflows", "read"),
        ("HEAD", "/tasks", "read"),
        ("POST", "/workflows", "write"),
        ("PATCH", "/tasks/MS-1", "write"),
        ("POST", "/requests/1/resolve", "write"),
        ("POST", "/events/tool", "write"),
        ("POST", "/projects", "write"),
        ("GET", "/auth/tokens", "admin"),
        ("POST", "/auth/tokens", "admin"),
        ("DELETE", "/auth/tokens/tok_1", "admin"),
        ("GET", "/auth/whoami", "read"),
    ],
)
def test_scope_map(method, path, scope):
    from board.auth.middleware import required_scope

    assert required_scope(method, path) == scope


def test_principal_in_state_and_contextvar(api, tokens):
    r = api.get("/_principal", headers=bearer(tokens["read"][1]))
    assert r.json() == {"ctx": ["t-read", "read", "agent"], "state": ["t-read", "read", "agent"]}


def test_existing_helpers_work_with_token(api, tokens):
    api.headers.update(bearer(tokens["write"][1]))
    wf = make_wf(api)
    assert api.get(f"/workflows/{wf['id']}").status_code == 200


# --- human vs agent tokens --------------------------------------------------


def test_token_kind_defaults_to_agent_and_human_is_kept(api, db_path):
    _, human = add_token(db_path, "dash", "write", "human")
    assert api.get("/_principal", headers=bearer(human)).json()["ctx"] == ["dash", "write", "human"]
    with pytest.raises(ValueError):
        add_token(db_path, "x", "write", "robot")


def test_human_only_actions_need_a_human_token(api, db_path, tokens):
    agent = bearer(tokens["write"][1])
    human = bearer(add_token(db_path, "dash", "write", "human")[1])
    wf = api.post("/workflows", json={**WF, "small": True, "criteria": CRITERIA}, headers=agent).json()["id"]
    r = api.post(f"/workflows/{wf}/transition", json={"action": "abandon", "reason": "no"}, headers=agent)
    assert r.status_code == 403 and r.json()["error"]["code"] == "HUMAN_REQUIRED"
    r = api.post(f"/workflows/{wf}/transition", json={"action": "abandon", "reason": "no"}, headers=human)
    assert r.status_code == 200 and r.json()["state"] == "abandoned"


def test_project_goal_needs_a_human_token(api, db_path, tokens):
    agent = bearer(tokens["write"][1])
    human = bearer(add_token(db_path, "dash", "write", "human")[1])
    body = {"id": "sim", "key": "SIM", "name": "Sim"}
    assert api.post("/projects", json=body, headers=agent).status_code == 201
    r = api.patch("/projects/sim", json={"goal": "a market model"}, headers=agent)
    assert r.status_code == 403 and r.json()["error"]["code"] == "HUMAN_REQUIRED"
    assert api.patch("/projects/sim", json={"context": "ok for agents"}, headers=agent).status_code == 200
    assert api.patch("/projects/sim", json={"goal": "a market model"}, headers=human).json()["goal"] == "a market model"


def test_whoami_reports_kind(api, db_path):
    _, human = add_token(db_path, "dash", "read", "human")
    assert api.get("/auth/whoami", headers=bearer(human)).json() == {
        "auth": "on", "name": "dash", "scope": "read", "kind": "human",
    }


# --- tokens table -----------------------------------------------------------


def test_tokens_stored_as_hash_only(db_path, tokens):
    token_id, token = tokens["write"]
    assert token.startswith("mao_") and len(token) == 4 + 43
    assert token_id.startswith("tok_") and len(token_id) == 12
    row = token_row(db_path, token_id)
    assert row["hash"] == service.hash_token(token) and len(row["hash"]) == 64
    with sqlite3.connect(db_path) as conn:
        dump = "\n".join(conn.iterdump())
    assert token not in dump


def test_token_name_unique_and_scope_checked(db_path, tokens):
    with pytest.raises(sqlite3.IntegrityError):
        add_token(db_path, "t-read", "write")
    with pytest.raises(ValueError):
        add_token(db_path, "other", "owner")


def test_last_used_at_written_at_most_once_a_minute(api, db_path, tokens, clock):
    token_id, token = tokens["read"]
    assert token_row(db_path, token_id)["last_used_at"] is None
    api.get("/workflows", headers=bearer(token))
    first = token_row(db_path, token_id)["last_used_at"]
    assert first == "2026-01-01T00:00:00Z"
    clock.advance(59)
    api.get("/workflows", headers=bearer(token))
    assert token_row(db_path, token_id)["last_used_at"] == first
    clock.advance(1)
    api.get("/workflows", headers=bearer(token))
    assert token_row(db_path, token_id)["last_used_at"] == "2026-01-01T00:01:00Z"


# --- startup checks (5.2) ---------------------------------------------------


@pytest.mark.parametrize("value", ["ON", "true", "", "yes"])
def test_invalid_mao_auth_fails_startup(monkeypatch, tmp_path, value):
    monkeypatch.setattr(config, "AUTH", value)
    with pytest.raises(RuntimeError, match="^MAO_AUTH must be on or off$"):
        create_app(tmp_path / "x.db")


@pytest.mark.parametrize("auth", ["on", "off"])
def test_short_admin_token_fails_startup(monkeypatch, tmp_path, auth):
    monkeypatch.setattr(config, "AUTH", auth)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "a" * 31)
    with pytest.raises(RuntimeError, match="MAO_ADMIN_TOKEN must be at least 32 characters"):
        create_app(tmp_path / "x.db")


def test_auth_on_without_any_admin_fails_startup(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", None)
    db_path = tmp_path / "x.db"
    with pytest.raises(RuntimeError, match="^MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token$"):
        create_app(db_path)
    add_token(db_path, "w", "write")
    token_id, _ = add_token(db_path, "adm", "admin")
    with Database(db_path).transaction(write=True) as conn:
        service.revoke_token(conn, token_id)
    with pytest.raises(RuntimeError, match="needs MAO_ADMIN_TOKEN or an admin token"):
        create_app(db_path)


def test_auth_on_with_db_admin_token_starts(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", None)
    db_path = tmp_path / "x.db"
    _, token = add_token(db_path, "adm", "admin")
    with TestClient(create_app(db_path)) as c:
        assert c.get("/workflows", headers=bearer(token)).status_code == 200
        assert_error(c.get("/workflows", headers=bearer(ADMIN_ENV)), 401, "UNAUTHORIZED", "invalid token")
