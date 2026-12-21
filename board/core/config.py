"""Server settings, read from MAO_* environment variables."""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

DB_PATH = Path(os.environ.get("MAO_JOBS_DB_PATH", _ROOT / "data" / "jobs.db"))
HOST = os.environ.get("MAO_HOST", "127.0.0.1")
PORT = int(os.environ.get("MAO_PORT", "8000"))

ADMIN_TOKEN = os.environ.get("MAO_ADMIN_TOKEN") or None
GITHUB_TOKEN = os.environ.get("MAO_GITHUB_TOKEN") or None  # of the repository owner's GitHub account
WEBHOOK_SECRET = os.environ.get("MAO_GITHUB_WEBHOOK_SECRET") or None
# owner/name of the repository that holds every project's QA tests and runs them with qa.yml.
QA_REPO = os.environ.get("MAO_QA_REPO") or None

# The flow also runs without any webhook, every this many seconds.
POLL_SECONDS = float(os.environ.get("MAO_POLL_SECONDS", "120"))
# A job with no mergeable PR this long after its last progress has failed. Last progress: the latest of the start
# of its latest run (implement or qa), its latest `resumed` event and the commit time of its PR head (if readable).
JOB_TIMEOUT_HOURS = float(os.environ.get("MAO_JOB_TIMEOUT_HOURS", "6"))
# How long a QA session may take to say it is done.
QA_TIMEOUT_HOURS = float(os.environ.get("MAO_QA_TIMEOUT_HOURS", "1"))


def routine_token(project_id: str) -> str | None:
    """MAO_ROUTINE_TOKEN, or MAO_ROUTINE_TOKEN_<PROJECT_ID> (e.g. _MAO_LAB) for a project with its own routine."""
    own = os.environ.get("MAO_ROUTINE_TOKEN_" + project_id.upper().replace("-", "_"))
    return own or os.environ.get("MAO_ROUTINE_TOKEN") or None
