"""Token management API (docs/design/deploy.md 5.5): /auth/tokens and /auth/whoami."""

import pytest
from fastapi.testclient import TestClient

from board.auth import service
from board.core import config
from board.main import create_app

ADMIN_ENV = "b" * 32
INFO_FIELDS = {"id", "name", "scope", "kind", "created_at", "last_used_at", "revoked_at"}


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN_ENV)
    with TestClient(create_app(tmp_path / "on.db")) as c:
        c.headers.update(bearer(ADMIN_ENV))
        yield c


def create(c, name, scope="write"):
    r = c.post("/auth/tokens", json={"name": name, "scope": scope})
    assert r.status_code == 201, r.text
    return r.json()


def assert_error(r, status, code, field=None):
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    if field is not None:
        assert err["field"] == field


# --- create ------------------------------------------------------------------


def test_create_returns_201_with_plaintext_once(on):
    body = create(on, "team-a", "write")
    assert set(body) == INFO_FIELDS | {"token"}
    assert body["id"].startswith("tok_") and len(body["id"]) == 12
    assert body["name"] == "team-a" and body["scope"] == "write"
    assert body["created_at"].endswith("Z")
    assert body["last_used_at"] is None and body["revoked_at"] is None
    plaintext = body["token"]
    assert plaintext.startswith("mao_") and len(plaintext) == 4 + 43
    # the new token works and is never shown again
    assert on.get("/auth/whoami", headers=bearer(plaintext)).json() == {"auth": "on", "name": "team-a", "scope": "write", "kind": "agent"}
    listed = on.get("/auth/tokens").json()
    assert all("token" not in t for t in listed)


def test_create_name_taken_409(on):
    create(on, "team-a")
    assert_error(on.post("/auth/tokens", json={"name": "team-a", "scope": "read"}), 409, "TOKEN_NAME_TAKEN", "name")


def test_name_stays_taken_after_revoke(on):
    tok = create(on, "team-a")
    assert on.delete(f"/auth/tokens/{tok['id']}").status_code == 204
    assert_error(on.post("/auth/tokens", json={"name": "team-a", "scope": "read"}), 409, "TOKEN_NAME_TAKEN", "name")


@pytest.mark.parametrize(
    "payload, field",
    [
        ({"name": "x", "scope": "owner"}, "scope"),
        ({"name": "x", "scope": "READ"}, "scope"),
        ({"name": "x"}, "scope"),
        ({"scope": "read"}, "name"),
        ({"name": "two\nlines", "scope": "read"}, "name"),
        ({"name": "x" * 65, "scope": "read"}, "name"),
        ({"name": "가" * 22, "scope": "read"}, "name"),  # 66 bytes
        ({"name": "   ", "scope": "read"}, "name"),
        ({"name": "x", "scope": "read", "extra": 1}, "extra"),
    ],
)
def test_create_validation_422(on, payload, field):
    r = on.post("/auth/tokens", json=payload)
    assert_error(r, 422, "VALIDATION_ERROR")
    assert r.json()["error"]["details"][0]["field"] == field


def test_name_64_bytes_ok(on):
    assert create(on, "x" * 64, "read")["name"] == "x" * 64


# --- list --------------------------------------------------------------------


def test_list_without_token_or_hash_in_created_order(on):
    a = create(on, "a-team", "read")
    b = create(on, "b-team", "admin")
    on.delete(f"/auth/tokens/{a['id']}")
    r = on.get("/auth/tokens")
    assert r.status_code == 200
    listed = r.json()
    assert [t["id"] for t in listed] == [a["id"], b["id"]]
    for t in listed:
        assert set(t) == INFO_FIELDS
    assert listed[0]["revoked_at"] is not None and listed[1]["revoked_at"] is None
    assert service.hash_token(b["token"]) not in r.text
    assert b["token"] not in r.text


# --- revoke ------------------------------------------------------------------


def test_delete_204_then_404(on):
    tok = create(on, "team-a")
    r = on.delete(f"/auth/tokens/{tok['id']}")
    assert r.status_code == 204 and r.content == b""
    assert_error(on.delete(f"/auth/tokens/{tok['id']}"), 404, "TOKEN_NOT_FOUND")
    assert_error(on.delete("/auth/tokens/tok_00000000"), 404, "TOKEN_NOT_FOUND")


def test_revoked_token_gets_401_on_next_request(on):
    tok = create(on, "team-a", "write")
    assert on.get("/tasks", headers=bearer(tok["token"])).status_code == 200
    on.delete(f"/auth/tokens/{tok['id']}")
    r = on.get("/tasks", headers=bearer(tok["token"]))
    assert r.status_code == 401
    assert r.json() == {"error": {"code": "UNAUTHORIZED", "message": "invalid token"}}


def test_admin_token_can_manage_tokens(on):
    admin = create(on, "ops", "admin")
    c = TestClient(on.app)
    other = c.post("/auth/tokens", json={"name": "t2", "scope": "read"}, headers=bearer(admin["token"]))
    assert other.status_code == 201
    assert c.delete(f"/auth/tokens/{other.json()['id']}", headers=bearer(admin["token"])).status_code == 204


# --- scopes ------------------------------------------------------------------


@pytest.mark.parametrize("scope", ["read", "write"])
def test_non_admin_gets_403_on_tokens(on, scope):
    tok = create(on, f"t-{scope}", scope)
    h = bearer(tok["token"])
    for r in (
        on.get("/auth/tokens", headers=h),
        on.post("/auth/tokens", json={"name": "n", "scope": "read"}, headers=h),
        on.delete(f"/auth/tokens/{tok['id']}", headers=h),
    ):
        assert r.status_code == 403
        assert r.json() == {"error": {"code": "FORBIDDEN", "message": "needs scope admin"}}
    assert [t["revoked_at"] for t in on.get("/auth/tokens").json()] == [None]


def test_tokens_without_bearer_401(on):
    c = TestClient(on.app)
    assert c.get("/auth/tokens").status_code == 401
    assert c.get("/auth/whoami").status_code == 401


# --- whoami ------------------------------------------------------------------


def test_whoami_on(on):
    assert on.get("/auth/whoami").json() == {"auth": "on", "name": "admin-env", "scope": "admin", "kind": "human"}
    tok = create(on, "dashboard-jh", "read")
    r = on.get("/auth/whoami", headers=bearer(tok["token"]))
    assert r.status_code == 200
    assert r.json() == {"auth": "on", "name": "dashboard-jh", "scope": "read", "kind": "agent"}


def test_whoami_off(client):
    r = client.get("/auth/whoami", headers=bearer("anything"))
    assert r.status_code == 200
    assert r.json() == {"auth": "off", "name": None, "scope": "admin", "kind": "human"}


def test_off_tokens_api_needs_no_token(client):
    tok = client.post("/auth/tokens", json={"name": "team-a", "scope": "read"})
    assert tok.status_code == 201
    assert [t["name"] for t in client.get("/auth/tokens").json()] == ["team-a"]
    assert client.delete(f"/auth/tokens/{tok.json()['id']}").status_code == 204
