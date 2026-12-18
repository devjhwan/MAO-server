"""The one log of projects, jobs and issues, and `system` as the actor of the server's own changes."""

from board.measures import service as measures
from board.measures.models import GradeRecord, NoteCreate

KEYS = {"id", "item_type", "item_id", "action", "detail", "actor", "at"}


def test_job_events(client, add, job):
    job_id = add()
    client.post(f"/jobs/{job_id}/cancel", json={"reason": "wrong"})
    events = job(job_id)["events"]
    assert all(set(e) == KEYS for e in events)
    assert [(e["item_type"], e["item_id"], e["action"], e["detail"], e["actor"]) for e in events] == [
        ("job", str(job_id), "queued", "", "admin-env"), ("job", str(job_id), "cancelled", "wrong", "admin-env")]


def test_the_server_is_the_system_actor(add, engine, job):
    job_id = add()
    engine.tick()
    assert [(e["action"], e["actor"]) for e in job(job_id)["events"]] == [("queued", "admin-env"), ("running", "system")]


def test_project_events(client, lab):
    assert client.patch("/projects/lab", json={"qa": False}).status_code == 200
    r = client.get("/projects/lab")
    assert r.status_code == 200
    got = r.json()
    assert {k: v for k, v in got.items() if k != "events"} == client.get("/projects").json()[0]
    assert [(e["item_type"], e["item_id"], e["action"], e["detail"], e["actor"]) for e in got["events"]] == [
        ("project", "lab", "created", "", "admin-env"), ("project", "lab", "updated", '{"qa": false}', "admin-env")]
    assert client.get("/projects/none").json()["error"]["code"] == "PROJECT_NOT_FOUND"


def test_grades_and_notes_name_their_actor(app, client, add):
    job_id = add()
    grade = {"code": "single", "commit_sha": "a" * 40, "tests_commit": "b" * 40, "passed": 1, "failed": 0, "invalid": 0}
    note = {"kind": "intervention", "label": "other", "text": "x"}
    assert client.post(f"/jobs/{job_id}/grades", json=grade).status_code == 201
    assert client.post(f"/jobs/{job_id}/notes", json=note).status_code == 201
    with app.state.db.transaction(write=True) as conn:  # no token: the server itself
        measures.add_grade(conn, job_id, GradeRecord(**grade))
        measures.add_note(conn, job_id, NoteCreate(**note))
        assert [r[0] for r in conn.execute("SELECT actor FROM grades ORDER BY id")] == ["admin-env", "system"]
        assert [r[0] for r in conn.execute("SELECT actor FROM notes ORDER BY id")] == ["admin-env", "system"]
        assert [r[0] for r in conn.execute("SELECT actor FROM events WHERE action IN ('grade', 'note') ORDER BY id")] == [
            "admin-env", "admin-env", "system", "system"]
