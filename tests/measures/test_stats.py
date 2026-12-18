"""Statistics per day, week or month (GET /stats)."""

from datetime import date, datetime, timedelta, timezone

import pytest

USAGE = {"input_tokens": 10, "output_tokens": 20, "cache_write_tokens": 30, "cache_read_tokens": 40, "cost_usd": 0.25}
ZERO = {k: 0 for k in USAGE}


@pytest.fixture
def insert(app, lab):
    """insert(created_at, events=[(action, at)], runs=[(kind, started_at, usage or None)], project) adds a job as stored."""
    def run(created_at, events=(), runs=(), project="lab"):
        with app.state.db.transaction(write=True) as conn:
            job_id = conn.execute(
                "INSERT INTO jobs (project_id, title, request, criteria, depends, state, created_at, updated_at)"
                " VALUES (?, 't', 'r', '[]', '[]', 'queued', ?, ?)", (project, created_at, created_at)).lastrowid
            for action, at in events:
                conn.execute("INSERT INTO events (item_type, item_id, action, actor, at) VALUES ('job', ?, ?, 'system', ?)",
                             (job_id, action, at))
            for kind, started_at, usage in runs:
                usage = usage or dict.fromkeys(USAGE)
                conn.execute(
                    f"INSERT INTO runs (job_id, kind, started_at, {', '.join(USAGE)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, kind, started_at, *(usage[k] for k in USAGE)))
        return job_id
    return run


def at(text: str):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def stats(client, **params):
    r = client.get("/stats", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def by_start(result):
    return {b["start"]: b for b in result["buckets"]}


def test_days_are_madrid_days_ending_today(client, lab, clock, insert):
    clock.now = at("2026-03-10T23:30:00Z")  # 00:30 on 11 March in Madrid (UTC+1)
    for created in ("2026-03-10T23:30:00Z", "2026-03-10T22:59:59Z",  # 11 March and 10 March in Madrid
                    "2026-02-09T23:00:00Z",                          # 00:00 on 10 February: the first day
                    "2026-02-09T22:59:59Z"):                         # 9 February: before the period
        insert(created)

    result = stats(client, unit="day")
    starts = [b["start"] for b in result["buckets"]]
    assert (result["unit"], result["project_id"], result["timezone"]) == ("day", None, "Europe/Madrid")
    assert starts == [(date(2026, 2, 10) + timedelta(days=n)).isoformat() for n in range(30)]
    assert [b["jobs"]["registered"] for b in result["buckets"]] == [1] + [0] * 27 + [1, 1]
    assert result["totals"]["jobs"]["registered"] == 3


def test_days_follow_summer_time(client, lab, clock, insert):
    clock.now = at("2026-07-01T22:30:00Z")  # 00:30 on 2 July in Madrid (UTC+2)
    insert("2026-07-01T21:59:59Z")  # 23:59 on 1 July
    insert("2026-07-01T22:00:00Z")  # 00:00 on 2 July
    buckets = by_start(stats(client, unit="day"))
    assert list(buckets)[-1] == "2026-07-02"
    assert buckets["2026-07-01"]["jobs"]["registered"] == buckets["2026-07-02"]["jobs"]["registered"] == 1


def test_weeks_start_on_monday(client, lab, clock, insert):
    clock.now = at("2026-03-15T23:30:00Z")  # 00:30 on Monday 16 March in Madrid
    insert("2026-03-15T22:59:59Z")  # Sunday 15 March: the week of 9 March
    insert("2026-03-15T23:00:00Z")  # Monday 16 March: the current week
    insert("2025-12-29T22:59:59Z")  # Monday 29 December 23:59: the first week
    insert("2025-12-28T22:59:59Z")  # Sunday 28 December: before the period

    result = stats(client, unit="week")
    starts = [date.fromisoformat(b["start"]) for b in result["buckets"]]
    assert starts == [date(2025, 12, 29) + timedelta(weeks=n) for n in range(12)]
    assert all(s.weekday() == 0 for s in starts)
    assert [b["jobs"]["registered"] for b in result["buckets"]] == [1] + [0] * 9 + [1, 1]


def test_months_cross_the_year(client, lab, clock, insert):
    clock.now = at("2026-01-31T23:30:00Z")  # 00:30 on 1 February in Madrid
    insert("2026-01-31T23:00:00Z")  # 1 February
    insert("2026-01-31T22:59:59Z")  # 31 January
    insert("2025-02-28T23:00:00Z")  # 1 March 2025: the first month
    insert("2025-02-28T22:59:59Z")  # 28 February 2025: before the period

    result = stats(client, unit="month")
    assert [b["start"] for b in result["buckets"]] == (
        [f"2025-{m:02}-01" for m in range(3, 13)] + ["2026-01-01", "2026-02-01"])
    assert [b["jobs"]["registered"] for b in result["buckets"]] == [1] + [0] * 9 + [1, 1]


def test_empty_buckets_are_zeros(client, lab, clock):
    clock.now = at("2026-05-05T10:00:00Z")
    empty = {"jobs": {"registered": 0, "released": 0},
             "minutes": {"waiting": 0, "working": 0, "attacking": 0, "total": 0},
             "usage": {"implement": ZERO, "qa": ZERO}}
    result = stats(client, unit="month")
    assert len(result["buckets"]) == 12 and result["buckets"][-1]["start"] == "2026-05-01"
    assert all(b == {"start": b["start"], **empty} for b in result["buckets"])
    assert result["totals"] == empty


def test_each_number_goes_where_it_happened(client, lab, clock, insert):
    clock.now = at("2026-04-20T12:00:00Z")
    insert("2026-04-10T08:00:00Z",
           events=[("queued", "2026-04-10T08:00:00Z"), ("running", "2026-04-11T08:00:00Z"),
                   ("staged", "2026-04-12T08:30:00Z"), ("released", "2026-04-15T08:00:00Z")],
           runs=[("implement", "2026-04-11T08:00:00Z", USAGE),
                 ("qa", "2026-04-12T08:00:00Z", {**USAGE, "cost_usd": 0.5}),
                 ("implement", "2026-04-12T08:10:00Z", None)])  # usage not recorded: 0

    buckets = by_start(stats(client, unit="day"))
    assert buckets["2026-04-10"]["jobs"] == {"registered": 1, "released": 0}
    assert buckets["2026-04-15"]["jobs"] == {"registered": 0, "released": 1}
    # The minutes of job_results, on the day the job reached staging
    assert buckets["2026-04-12"]["minutes"] == {"waiting": 1440.0, "working": 1470.0, "attacking": 30.0, "total": 2910.0}
    assert buckets["2026-04-10"]["minutes"]["total"] == buckets["2026-04-15"]["minutes"]["total"] == 0
    assert buckets["2026-04-11"]["usage"] == {"implement": USAGE, "qa": ZERO}
    assert buckets["2026-04-12"]["usage"] == {"implement": ZERO, "qa": {**USAGE, "cost_usd": 0.5}}


def test_totals_add_up_the_period(client, lab, clock, insert):
    clock.now = at("2026-04-20T12:00:00Z")
    for day in ("2026-04-01", "2026-04-19"):
        insert(f"{day}T10:00:00Z", events=[("queued", f"{day}T10:00:00Z"), ("running", f"{day}T10:15:00Z"),
                                          ("staged", f"{day}T11:00:00Z")],
               runs=[("implement", f"{day}T10:15:00Z", USAGE)])
    insert("2026-01-01T10:00:00Z", runs=[("implement", "2026-01-01T10:00:00Z", USAGE)])  # before the period

    totals = stats(client, unit="day")["totals"]
    assert totals["jobs"] == {"registered": 2, "released": 0}
    assert totals["minutes"] == {"waiting": 30.0, "working": 90.0, "attacking": 0, "total": 120.0}
    assert totals["usage"]["implement"] == {**{k: 2 * v for k, v in USAGE.items()}, "cost_usd": 0.5}


def test_break_runs_count_as_qa(client, lab, clock, insert):
    clock.now = at("2026-04-20T12:00:00Z")
    insert("2026-04-20T08:00:00Z", runs=[("break", "2026-04-20T09:00:00Z", USAGE),
                                         ("qa", "2026-04-20T10:00:00Z", USAGE)])
    usage = stats(client, unit="day")["buckets"][-1]["usage"]
    assert usage == {"implement": ZERO, "qa": {**{k: 2 * v for k, v in USAGE.items()}, "cost_usd": 0.5}}


def test_one_project_or_all(client, lab, clock, insert):
    clock.now = at("2026-04-20T12:00:00Z")
    r = client.post("/projects", json={"id": "other", "name": "Other", "repo": "me/other", "routine_id": "trig_2"})
    assert r.status_code == 201, r.text
    insert("2026-04-20T08:00:00Z", runs=[("implement", "2026-04-20T09:00:00Z", USAGE)])
    insert("2026-04-20T08:00:00Z", project="other", runs=[("implement", "2026-04-20T09:00:00Z", USAGE)])
    insert("2026-04-20T08:00:00Z", project="other")

    registered = lambda **p: stats(client, unit="week", **p)["totals"]["jobs"]["registered"]  # noqa: E731
    assert (registered(), registered(project_id="lab"), registered(project_id="other")) == (3, 1, 2)
    lab_only = stats(client, unit="week", project_id="lab")
    assert lab_only["project_id"] == "lab" and lab_only["totals"]["usage"]["implement"] == USAGE


@pytest.mark.parametrize("params, status, code", [
    ({"unit": "year"}, 400, "INVALID_REQUEST"),
    ({}, 400, "INVALID_REQUEST"),
    ({"unit": "day", "project_id": "nope"}, 404, "PROJECT_NOT_FOUND"),
])
def test_errors(client, lab, params, status, code):
    r = client.get("/stats", params=params)
    assert r.status_code == status and r.json()["error"]["code"] == code


def test_a_read_token_may_see_them(client, lab):
    token = client.post("/auth/tokens", json={"name": "reader", "scope": "read"}).json()["token"]
    r = client.get("/stats", params={"unit": "day"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and len(r.json()["buckets"]) == 30
