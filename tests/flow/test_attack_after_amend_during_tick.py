"""An amendment that lands while the engine is talking to GitHub must reach the break session started after it."""

NEW = {"request": "Please add divide, rounded to two places", "criteria": ["divide(1, 3) == 0.33"]}


def test_break_session_started_after_an_amendment_gets_the_new_text(client, add, engine, github, routines):
    job_id = add(light=False)
    engine.tick()  # the implement session starts
    github.open(f"claude/job-{job_id}-1", sha="a" * 40)
    github.checks["a" * 40] = "success"

    check = github.check
    amended = []

    def check_while_the_user_amends(repo, sha, name):
        # The user corrects the job (PATCH /jobs/{id}) while the engine waits for GitHub's answer.
        if not amended:
            r = client.patch(f"/jobs/{job_id}", json=NEW)
            assert r.status_code == 200, r.text
            amended.append(r.json())
        return check(repo, sha, name)

    github.check = check_while_the_user_amends
    engine.tick()  # sees the checks pass, then starts the break session

    assert amended, "the amendment was not made"
    text = routines.fired[-1][2]
    assert "Try to break" in text
    # The break session was started after the amendment was stored, so it must get the new text.
    assert NEW["request"] in text and "1. divide(1, 3) == 0.33" in text
    assert "Please add it" not in text
