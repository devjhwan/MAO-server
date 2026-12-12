from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from board.core.models import Line, Strict, Text

Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Count = Annotated[int, Field(ge=0)]
TestName = Annotated[str, StringConstraints(min_length=1)]  # exact, any length: it must be a failure already stored

# kind -> the labels a note of that kind may have
LABELS = {
    "intervention": ("direct_fix", "other"),  # cancel, retry and merges by a person are recorded by the server
    "bug": ("hidden_test", "person"),          # found after staging: by a hidden test, or by the user
    "verdict": ("real", "minor", "wrong"),     # what a failed QA test (or a BROKEN break verdict) turned out to be
    "hidden_tests": ("reviewed", "not_reviewed", "invalid"),
}


class NoteCreate(Strict):
    kind: Literal["intervention", "bug", "verdict", "hidden_tests"]
    label: Annotated[str, Field(description=(
        "intervention: direct_fix | other. bug: hidden_test | person. "
        "verdict: real (the test caught a real bug) | minor (a bug, but minor) | wrong (the test itself was wrong). "
        "hidden_tests: reviewed | not_reviewed (whether the user saw them before the job was registered) | invalid"))]
    text: Annotated[Text, Field(description=(
        "What happened and why. hidden_tests: the commit of mao-hidden-tests, and for invalid the tests and the reason"))]
    run_id: Annotated[int | None, Field(description="verdict: the QA (or older break) run whose verdict this classifies")] = None
    test: Annotated[TestName | None, Field(description=(
        "verdict on a QA run (required): the failed test this classifies, exactly as `failures[].test` of the "
        "qa-result.json of the run's first qa.yml check with a result (checks that ended in an error are skipped). A later note on the same test replaces it in the results. "
        "Not given for break runs"))] = None


class UsageRecord(Strict):
    input_tokens: Count
    output_tokens: Count
    cache_write_tokens: Count
    cache_read_tokens: Count
    cost_usd: Annotated[float, Field(ge=0, description="costUSD of the session log: list price, for comparison only")]


class GradeRecord(Strict):
    code: Annotated[Literal["before", "final", "single"], Field(description=(
        "before: the commit the first QA session checked. final: the commit merged to staging. "
        "single: the result of the single-session comparison"))]
    commit_sha: Annotated[Sha, Field(description="The commit the hidden tests ran on")]
    tests_commit: Annotated[Sha, Field(description="The commit of mao-hidden-tests that was run")]
    passed: Count
    failed: Count
    invalid: Annotated[int, Field(ge=0, description="Hidden tests left out as invalid")] = 0


class Reason(Strict):
    reason: Annotated[Line | None, Field(description="Why, in the user's words; kept as a measure of intervention")] = None


class StatsQuery(Strict):
    unit: Annotated[Literal["day", "week", "month"], Field(description=(
        "day: the last 30 days. week: the last 12 weeks, from Monday. month: the last 12 months. "
        "In Europe/Madrid time; the last bucket is the current one"))]
    project_id: Annotated[str | None, Field(description="Only this project; all projects when not given")] = None
