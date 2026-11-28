"""Task IDs `<KEY>-<n>`: every task belongs to a project and is numbered per project key."""

import threading

import httpx

from board.core import config
from helpers import claim, error, make, status


def project(client, project_id="mao-server", key="MS", repo_path="C:/work/ms"):
    r = client.post("/projects", json={"id": project_id, "key": key, "name": project_id, "repo_path": repo_path})
    assert r.status_code == 201, r.text
    return r.json()


def ids(client, **params):
    return [t["id"] for t in client.get("/tasks", params=params).json()]


def test_first_task_of_project_is_key_1(client):
    project(client)
    t = make(client, project_id="mao-server")
    assert t["id"] == "MS-1" and t["project_id"] == "mao-server"
    assert make(client, project_id="mao-server")["id"] == "MS-2"
    assert client.get("/tasks/MS-1").json()["id"] == "MS-1"


def test_projects_count_independently(client):
    project(client)
    project(client, "web", "WEB", "/srv/web")
    created = [make(client, project_id=p)["id"] for p in ("mao-server", "web", "inbox", "mao-server", "web", "web")]
    assert created == ["MS-1", "WEB-1", "INBOX-1", "MS-2", "WEB-2", "WEB-3"]
    assert ids(client) == created  # creation order, across projects
    assert ids(client, project_id="web") == ["WEB-1", "WEB-2", "WEB-3"]


def test_order_is_creation_order_not_id_string(client):
    project(client)
    created = [make(client, project_id="mao-server")["id"] for _ in range(11)]
    assert created == [f"MS-{i}" for i in range(1, 12)]
    assert ids(client) == created  # MS-10 after MS-9, not after MS-1
    # claim-next "oldest first" also follows creation order.
    assert claim(client, "w", project_id="mao-server").json()["id"] == "MS-1"


def test_missing_project_is_422_project_required(client):
    r = client.post("/tasks", json={"goal": "x", "assignee": "w"})
    assert error(r) == (422, "PROJECT_REQUIRED")
    body = r.json()["error"]
    assert body["field"] == "project_id" and "inbox" in body["message"]
    r = client.post("/tasks", json={"goal": "x", "assignee": "w", "project_id": None})
    assert error(r) == (422, "PROJECT_REQUIRED")
    assert client.get("/tasks").json() == []
    # The failed request did not consume a number.
    assert make(client)["id"] == "INBOX-1"


def test_blocker_via_dependents_inherits_project_and_key(client):
    project(client)
    make(client, project_id="mao-server")
    r = client.post("/tasks", json={"goal": "decide spec", "assignee": "w", "dependents": ["MS-1"]})  # no project_id
    assert r.status_code == 201, r.text
    blocker = r.json()
    assert blocker["id"] == "MS-2" and blocker["project_id"] == "mao-server"
    assert client.get("/tasks/MS-1").json()["depends"] == ["MS-2"]


def test_escalation_gets_project_key(client):
    project(client)
    make(client, project_id="mao-server", assignee="coder", reviewer="reviewer")
    for _ in range(config.REVIEW_MAX_REJECTIONS):
        t = claim(client, "coder", project_id="mao-server").json()
        status(client, "MS-1", "DONE", lease_id=t["lease_id"], artifacts=["/b"])
        r = claim(client, "reviewer", project_id="mao-server").json()
        status(client, "MS-1", "TODO", lease_id=r["lease_id"], review_notes="no")
    esc = client.get("/tasks/MS-2").json()
    assert esc["project_id"] == "mao-server" and esc["goal"] == "Resolve repeated review rejection of MS-1"
    assert client.get("/tasks/MS-1").json()["depends"] == ["MS-2"]


def test_deleted_numbers_are_not_reused(client):
    project(client)
    make(client, project_id="mao-server")
    make(client, project_id="mao-server")
    assert client.delete("/tasks/MS-2").status_code == 204
    assert make(client, project_id="mao-server")["id"] == "MS-3"


def test_numbers_continue_after_project_recreated_with_same_key(client):
    project(client)
    make(client, project_id="mao-server")
    make(client, project_id="mao-server")
    for task_id in ("MS-1", "MS-2"):
        assert client.delete(f"/tasks/{task_id}").status_code == 204
    assert client.delete("/projects/mao-server").status_code == 204
    project(client)  # same id and key
    assert make(client, project_id="mao-server")["id"] == "MS-3"
    # The counter follows the key, not the project id.
    assert client.delete("/tasks/MS-3").status_code == 204
    assert client.delete("/projects/mao-server").status_code == 204
    project(client, "renamed", "MS")
    assert make(client, project_id="renamed")["id"] == "MS-4"


def test_claim_without_project_id_gets_inbox_tasks_only(client):
    project(client)
    make(client, project_id="mao-server")  # MS-1, oldest
    make(client)                           # INBOX-1
    assert claim(client, "w").json()["id"] == "INBOX-1"
    assert claim(client, "w").status_code == 204  # never MS-1
    make(client)                           # INBOX-2
    assert claim(client, "w", project_id=None).json()["id"] == "INBOX-2"
    assert claim(client, "w", project_id="inbox").status_code == 204
    assert claim(client, "w", project_id="mao-server").json()["id"] == "MS-1"


def test_concurrent_creates_get_distinct_gapless_numbers(server_url):
    n = 20
    with httpx.Client(base_url=server_url) as c:
        for p, key in (("ms", "MS"), ("web", "WEB")):
            r = c.post("/projects", json={"id": p, "key": key, "name": p, "repo_path": f"/srv/{p}"})
            assert r.status_code == 201, r.text

    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        with httpx.Client(base_url=server_url, timeout=30) as c:
            barrier.wait()
            r = c.post("/tasks", json={"goal": f"t{i}", "assignee": "w", "project_id": "ms" if i % 2 else "web"})
            results[i] = (r.status_code, r.json().get("id"))

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(code == 201 for code, _ in results), results
    created = [task_id for _, task_id in results]
    assert len(set(created)) == n
    assert sorted(x for x in created if x.startswith("MS-")) == sorted(f"MS-{i}" for i in range(1, n // 2 + 1))
    assert sorted(x for x in created if x.startswith("WEB-")) == sorted(f"WEB-{i}" for i in range(1, n // 2 + 1))
    with httpx.Client(base_url=server_url) as c:
        listed = [t["id"] for t in c.get("/tasks", params={"project_id": "ms"}).json()]
    # Creation order within a project matches its numbering.
    assert listed == [f"MS-{i}" for i in range(1, n // 2 + 1)]
