"""Concurrent requests against a real server (threads + real HTTP + SQLite locking).

Contention happens between instances sharing an assignee (e.g. several spawned
"coder" agents), since claim-next only hands a worker its own tasks.
"""

import threading
from collections import Counter

import httpx


def _fire_together(n, fn):
    """Run fn(client, i) in n threads released at the same instant; return results by index."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        with httpx.Client(timeout=30) as c:
            barrier.wait()
            results[i] = fn(c, i)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_two_simultaneous_claims_on_one_task(server_url):
    # Repeat to make a lucky interleaving unlikely to hide a race.
    with httpx.Client(base_url=server_url) as c:
        for _ in range(30):
            task_id = c.post("/tasks", json={"goal": "race", "assignee": "coder", "project_id": "inbox"}).json()["id"]

            results = _fire_together(
                2,
                lambda cl, i: cl.post(
                    f"{server_url}/tasks/claim-next",
                    json={"assignee": "coder"},
                    headers={"X-Actor": f"coder-{i}"},
                ),
            )

            codes = sorted(r.status_code for r in results)
            assert codes == [200, 204], [r.text for r in results]
            winner_idx = next(i for i, r in enumerate(results) if r.status_code == 200)
            winner = results[winner_idx].json()
            assert winner["id"] == task_id
            assert winner["version"] == 2

            claimed = [e for e in c.get(f"/tasks/{task_id}/history").json() if e["type"] == "claimed"]
            assert len(claimed) == 1
            assert claimed[0]["actor"] == f"coder-{winner_idx}"


def test_many_instances_each_task_claimed_exactly_once(server_url):
    n_tasks, n_instances = 25, 10
    with httpx.Client(base_url=server_url) as c:
        for _ in range(n_tasks):
            c.post("/tasks", json={"goal": "bulk", "assignee": "coder", "project_id": "inbox"})
        for _ in range(5):
            c.post("/tasks", json={"goal": "other role", "assignee": "reviewer", "project_id": "inbox"})

    def drain(cl, i):
        got = []
        while True:
            r = cl.post(
                f"{server_url}/tasks/claim-next",
                json={"assignee": "coder"},
                headers={"X-Actor": f"coder-{i}"},
            )
            if r.status_code == 204:
                return got
            assert r.status_code == 200, r.text
            got.append(r.json()["id"])

    per_instance = _fire_together(n_instances, drain)
    claimed = [tid for ids in per_instance for tid in ids]
    assert len(claimed) == n_tasks
    assert len(set(claimed)) == n_tasks

    with httpx.Client(base_url=server_url) as c:
        coder = c.get("/tasks?assignee=coder").json()
        assert all(t["status"] == "IN_PROGRESS" for t in coder)
        reviewer = c.get("/tasks?assignee=reviewer").json()
        assert all(t["status"] == "TODO" for t in reviewer)

        events = c.get("/events?limit=500").json()
        claims = [e for e in events if e["type"] == "claimed"]
        assert set(Counter(e["task_id"] for e in claims).values()) == {1}
        owner = {tid: f"coder-{i}" for i, ids in enumerate(per_instance) for tid in ids}
        assert all(e["actor"] == owner[e["task_id"]] for e in claims)


def test_simultaneous_status_changes_with_same_version(server_url):
    with httpx.Client(base_url=server_url) as c:
        c.post("/tasks", json={"goal": "cas", "assignee": "w", "project_id": "inbox"})

    results = _fire_together(
        2,
        lambda cl, i: cl.post(
            f"{server_url}/tasks/INBOX-1/status",
            json={"to": "IN_PROGRESS", "expected_version": 1},
        ),
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409]
    loser = next(r for r in results if r.status_code == 409).json()
    assert loser["error"]["code"] == "VERSION_CONFLICT"
