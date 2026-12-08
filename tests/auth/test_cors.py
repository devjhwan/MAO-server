"""CORS for exact origins from MAO_CORS_ORIGINS, outside the auth middleware (docs/design/deploy.md 5.6)."""

import pytest
from fastapi.testclient import TestClient

from board.core import config
from board.main import create_app

ADMIN_ENV = "a" * 32
ORIGIN = "https://board.example.com"
OTHER = "https://evil.example.com"


def preflight(client, origin, method="POST", path="/workflows", headers="Authorization, Content-Type, X-Actor"):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": headers,
        },
    )


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(config, "AUTH", "on")
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN_ENV)


@pytest.fixture
def cors_client(monkeypatch, auth_on, tmp_path):
    monkeypatch.setattr(config, "CORS_ORIGINS", f" {ORIGIN} , https://other.example.org/ ")
    with TestClient(create_app(tmp_path / "cors.db")) as c:
        yield c


def test_preflight_from_listed_origin_needs_no_token(cors_client):
    r = preflight(cors_client, ORIGIN)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == ORIGIN
    methods = {m.strip() for m in r.headers["access-control-allow-methods"].split(",")}
    assert methods == {"GET", "POST", "PUT", "PATCH", "DELETE"}
    allowed = r.headers["access-control-allow-headers"].lower()
    for h in ("authorization", "content-type", "x-actor"):
        assert h in allowed
    assert r.headers["access-control-max-age"] == "600"
    assert "access-control-allow-credentials" not in r.headers


def test_put_preflight_passes(cors_client):
    r = preflight(cors_client, ORIGIN, method="PUT", path="/workflows/INBOX-W1/criteria")
    assert r.status_code == 200, r.text
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert "PUT" in r.headers["access-control-allow-methods"]


def test_second_listed_origin_with_trailing_slash_trimmed(cors_client):
    r = preflight(cors_client, "https://other.example.org")
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://other.example.org"


def test_unlisted_origin_gets_no_allow_origin(cors_client):
    r = preflight(cors_client, OTHER)
    assert "access-control-allow-origin" not in r.headers
    r = cors_client.get("/health", headers={"Origin": OTHER})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers


def test_401_and_403_carry_cors_headers(cors_client):
    r = cors_client.get("/tasks", headers={"Origin": ORIGIN})
    assert r.status_code == 401
    assert r.headers["access-control-allow-origin"] == ORIGIN
    created = cors_client.post(
        "/auth/tokens",
        json={"name": "reader", "scope": "read"},
        headers={"Authorization": f"Bearer {ADMIN_ENV}"},
    )
    assert created.status_code == 201
    r = cors_client.post(
        "/tasks",
        json={"goal": "g", "assignee": "w", "project_id": "inbox"},
        headers={"Origin": ORIGIN, "Authorization": f"Bearer {created.json()['token']}"},
    )
    assert r.status_code == 403
    assert r.headers["access-control-allow-origin"] == ORIGIN


def test_authorized_request_has_allow_origin(cors_client):
    r = cors_client.get("/tasks", headers={"Origin": ORIGIN, "Authorization": f"Bearer {ADMIN_ENV}"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == ORIGIN


def test_empty_env_adds_no_cors_headers(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CORS_ORIGINS", "")
    with TestClient(create_app(tmp_path / "plain.db")) as c:
        r = c.get("/health", headers={"Origin": ORIGIN})
        assert r.status_code == 200
        assert not [h for h in r.headers if h.lower().startswith("access-control-")]
        r = preflight(c, ORIGIN)
        assert not [h for h in r.headers if h.lower().startswith("access-control-")]


@pytest.mark.parametrize("raw", ["*", f"{ORIGIN},*", " * "])
def test_star_fails_startup(monkeypatch, tmp_path, raw):
    monkeypatch.setattr(config, "CORS_ORIGINS", raw)
    with pytest.raises(RuntimeError, match=r"MAO_CORS_ORIGINS"):
        create_app(tmp_path / "star.db")


def test_cors_origins_parsing():
    assert config.cors_origins("") == []
    assert config.cors_origins(" , ") == []
    assert config.cors_origins(f"{ORIGIN}/, {OTHER}") == [ORIGIN, OTHER]
