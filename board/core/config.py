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
TITLE_MAX_BYTES = 150  # workflow and task titles
WORKFLOW_GOAL_MAX_BYTES = 500
INTENT_MAX_BYTES = 8000  # the human's words, verbatim
INTERPRETATION_MAX_BYTES = 4000
CRITERION_MAX_BYTES = 300
EVIDENCE_MAX_BYTES = 2000
REVIEW_NOTES_MAX_BYTES = 2000
REASON_MAX_BYTES = 300
CONSTRAINTS_MAX_BYTES = 1000
INPUTS_MAX_BYTES = 2000
TASK_NOTE_MAX_BYTES = 8000
LEAD_RISKS_MAX_BYTES = 1000
REQUEST_TEXT_MAX_BYTES = 4000  # questions, answers, verbatim words
SESSION_ID_MAX_BYTES = 128
TOOL_NAME_MAX_BYTES = 128
TOOL_TARGET_MAX_BYTES = 300
ACTOR_MAX_BYTES = 64

# Projects
PROJECT_NAME_MAX_BYTES = 100
PROJECT_PATH_MAX_BYTES = 1024
PROJECT_BRANCH_MAX_BYTES = 100
PROJECT_CONTEXT_MAX_BYTES = 1000
PROJECT_SETUP_MAX_BYTES = 500
PROJECT_TEST_COMMAND_MAX_BYTES = 200
PROJECT_CONVENTIONS_MAX_BYTES = 600
PROJECT_TEXT_MAX_BYTES = 4000  # goal, strategy, feedback
PROJECT_REPOS_MAX = 20

LIST_MAX_ITEMS = 20
ARTIFACTS_MAX_ITEMS = 50
ARTIFACT_MAX_BYTES = 1024
CRITERIA_MIN = 3
CRITERIA_MAX = 7
WORKFLOW_DEPENDS_MAX = 20

# Concurrency caps (docs/design/workflow-model.md 4.3)
MAX_ACTIVE_WORKFLOWS = int(os.environ.get("MAO_MAX_ACTIVE_WORKFLOWS", "3"))
MAX_ACTIVE_PER_REPO = int(os.environ.get("MAO_MAX_ACTIVE_PER_REPO", "1"))

# Risk signals (4.5)
STALE_SECONDS = int(os.environ.get("MAO_STALE_SECONDS", "3600"))
LEAD_LOST_SECONDS = int(os.environ.get("MAO_LEAD_LOST_SECONDS", "300"))

# Housekeeping: tool events of finished workflows are dropped after this many days.
TOOL_EVENT_RETENTION_DAYS = int(os.environ.get("MAO_TOOL_EVENT_RETENTION_DAYS", "30"))
SWEEP_SECONDS = float(os.environ.get("MAO_SWEEP_SECONDS", "3600"))
