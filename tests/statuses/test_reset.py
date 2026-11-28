"""POST /statuses/reset restores the defaults file (docs/design/statuses.md 7.2)."""

import json

from board.core import config
from helpers import error, get, make, status

STAMPS = ("created_at", "updated_at")


def snapshot(client):
    def strip(rows):
        return [{k: v for k, v in r.items() if k not in STAMPS} for r in rows]
    return strip(client.get("/statuses").json()), strip(client.get("/transitions").json())


def defaults_file():
    return json.loads(config.STATUS_DEFAULTS_PATH.read_text(encoding="utf-8"))


def add(client, path, body):
    r = client.post(path, json=body)
    assert r.status_code == 201, r.text


def customize(client):
    add(client, "/statuses", {"id": "BACKLOG", "kind": "ready", "position": 15})
    add(client, "/transitions", {"id": "triage", "from_status": "TODO", "to_status": "BACKLOG"})
    assert client.patch("/statuses/TODO", json={"label": "To do"}).status_code == 200
    assert client.delete("/transitions/approve").status_code == 204


def test_reset_restores_defaults_after_edits(client):
    before = snapshot(client)
    customize(client)
    assert snapshot(client) != before

    r = client.post("/statuses/reset")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"statuses", "transitions"}
    stripped = (
        [{k: v for k, v in s.items() if k not in STAMPS} for s in body["statuses"]],
        [{k: v for k, v in t.items() if k not in STAMPS} for t in body["transitions"]],
    )
    assert stripped == before
    assert snapshot(client) == before
    # the 5.8 set: exactly what the defaults file lists, all at version 1
    data = defaults_file()
    assert sorted(s["id"] for s in body["statuses"]) == sorted(s["id"] for s in data["statuses"])
    assert sorted(t["id"] for t in body["transitions"]) == sorted(t["id"] for t in data["transitions"])
    assert len(body["statuses"]) == 6 and len(body["transitions"]) == 9
    assert {x["version"] for x in body["statuses"] + body["transitions"]} == {1}


def test_reset_keeps_tasks_in_default_statuses(client):
    todo = make(client)
    customize(client)
    r = client.post("/statuses/reset")
    assert r.status_code == 200, r.text
    after = get(client, todo["id"])
    assert after["status"] == "TODO" and after["version"] == todo["version"]


def test_reset_refused_when_task_uses_custom_status(client):
    customize(client)
    t = make(client)
    assert status(client, t["id"], "BACKLOG").json()["status"] == "BACKLOG"
    t = get(client, t["id"])
    before = snapshot(client)

    r = client.post("/statuses/reset")
    assert error(r) == (409, "STATUS_IN_USE")
    assert r.json()["error"]["statuses"] == ["BACKLOG"]
    assert snapshot(client) == before
    assert get(client, t["id"]) == t


def test_reset_with_invalid_file_changes_nothing(client, tmp_path, monkeypatch):
    customize(client)
    before = snapshot(client)
    data = defaults_file()
    data["statuses"] = [s for s in data["statuses"] if s["kind"] != "done"]
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(config, "STATUS_DEFAULTS_PATH", path)

    r = client.post("/statuses/reset")
    assert error(r) == (500, "INVALID_STATUS_DEFAULTS")
    assert "invalid status defaults" in r.json()["error"]["message"]
    assert snapshot(client) == before


def test_reset_uses_configured_file(client, tmp_path, monkeypatch):
    data = defaults_file()
    data["statuses"].append({"id": "TESTING", "kind": "active", "position": 35})
    data["transitions"].append({"id": "test", "from_status": "IN_PROGRESS", "to_status": "TESTING"})
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(config, "STATUS_DEFAULTS_PATH", path)

    body = client.post("/statuses/reset").json()
    assert "TESTING" in [s["id"] for s in body["statuses"]]
    assert "test" in [t["id"] for t in body["transitions"]]
