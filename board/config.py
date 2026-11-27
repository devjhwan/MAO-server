"""Server settings and field limits. Override paths/ports with MAO_* env vars."""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]  # repository root: data/ stays where it was

DB_PATH = Path(os.environ.get("MAO_DB_PATH", _ROOT / "data" / "mao.db"))
HOST = os.environ.get("MAO_HOST", "127.0.0.1")
PORT = int(os.environ.get("MAO_PORT", "8000"))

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

LIST_MAX_ITEMS = 20
INPUT_FILES_MAX_ITEMS = 50
ARTIFACTS_MAX_ITEMS = 50
ARTIFACT_MAX_BYTES = 1024

# Leases: an IN_PROGRESS task returns to TODO if not heartbeated in time.
LEASE_DEFAULT_SECONDS = 600
LEASE_MIN_SECONDS = 10
LEASE_MAX_SECONDS = 86400
LEASE_SWEEP_SECONDS = float(os.environ.get("MAO_LEASE_SWEEP_SECONDS", "5"))

# Review circuit breaker: every Nth rejection of a task (N, 2N, ...) the server
# adds an escalation task that the rejected task waits for. 0 disables it.
REVIEW_MAX_REJECTIONS = int(os.environ.get("MAO_REVIEW_MAX_REJECTIONS", "3"))
ESCALATION_ASSIGNEE = os.environ.get("MAO_ESCALATION_ASSIGNEE", "human")

# Dispatcher (launcher process that starts workers): it reports every few seconds;
# without a report for this long it is shown as not alive.
DISPATCHER_STALE_SECONDS = 30
DISPATCHER_MAX_WORKERS_LISTED = 50
