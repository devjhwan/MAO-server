"""Server settings and field limits. Override paths/ports with MAO_* env vars."""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]  # parent of the directory holding board/ (as before the core/ move)

DB_PATH = Path(os.environ.get("MAO_DB_PATH", _ROOT / "data" / "mao.db"))
HOST = os.environ.get("MAO_HOST", "127.0.0.1")
PORT = int(os.environ.get("MAO_PORT", "8000"))

# Bearer-token auth (docs/design/deploy.md 5.2). "off" (default) checks nothing;
# create_app validates both values at call time. An empty MAO_ADMIN_TOKEN means unset.
AUTH = os.environ.get("MAO_AUTH", "off")
ADMIN_TOKEN = os.environ.get("MAO_ADMIN_TOKEN") or None

# CORS (docs/design/deploy.md 5.6): comma-separated exact origins. Empty = no CORS
# middleware. create_app parses it at call time with `cors_origins`.
CORS_ORIGINS = os.environ.get("MAO_CORS_ORIGINS", "")


def cors_origins(raw: str) -> list[str]:
    """Exact origins from MAO_CORS_ORIGINS; `*` is refused (RuntimeError)."""
    origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    if "*" in origins:
        raise RuntimeError("MAO_CORS_ORIGINS must list exact origins, not *")
    return origins

# Field limits (UTF-8 bytes). List limits apply to the sum of all items.
GOAL_MAX_BYTES = 150
CONTEXT_MAX_BYTES = 600
CONSTRAINTS_MAX_BYTES = 300
ACCEPTANCE_CRITERIA_MAX_BYTES = 500
ASSIGNEE_MAX_BYTES = 64
REVIEW_NOTES_MAX_BYTES = 600

# Projects: shared context every worker of the project gets with its task.
PROJECT_NAME_MAX_BYTES = 100
PROJECT_PATH_MAX_BYTES = 1024
PROJECT_BRANCH_MAX_BYTES = 100
PROJECT_CONTEXT_MAX_BYTES = 1000
PROJECT_SETUP_MAX_BYTES = 500
PROJECT_TEST_COMMAND_MAX_BYTES = 200
PROJECT_CONVENTIONS_MAX_BYTES = 600

# Keys for projects that predate `key`, filled once at startup: "id=KEY,id=KEY".
# Projects not listed get a derived key (board/projects/keys.py).
PROJECT_KEYS = os.environ.get("MAO_PROJECT_KEYS", "")

LIST_MAX_ITEMS = 20
INPUT_FILES_MAX_ITEMS = 50
ARTIFACTS_MAX_ITEMS = 50
ARTIFACT_MAX_BYTES = 1024

# Leases: an `active` task returns to the default `ready` status if not heartbeated in time.
LEASE_DEFAULT_SECONDS = 600
LEASE_MIN_SECONDS = 10
LEASE_MAX_SECONDS = 86400
LEASE_SWEEP_SECONDS = float(os.environ.get("MAO_LEASE_SWEEP_SECONDS", "5"))

# Review circuit breaker: every Nth rejection of a task (N, 2N, ...) the server
# adds an escalation task that the rejected task waits for. 0 disables it.
REVIEW_MAX_REJECTIONS = int(os.environ.get("MAO_REVIEW_MAX_REJECTIONS", "3"))
ESCALATION_ASSIGNEE = os.environ.get("MAO_ESCALATION_ASSIGNEE", "human")

# Task statuses and transitions (docs/design/statuses.md). The DB is seeded from
# this file when the statuses table is empty; create_app reads it at call time.
STATUS_DEFAULTS_PATH = Path(
    os.environ.get("MAO_STATUS_DEFAULTS", Path(__file__).resolve().parents[1] / "statuses" / "defaults.json")
)
STATUS_LABEL_MAX_BYTES = 64
STATUS_DESCRIPTION_MAX_BYTES = 300  # statuses and transitions
STATUSES_MAX = 32
TRANSITIONS_MAX = 128
