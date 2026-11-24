"""Server settings and field limits. Override paths/ports with MAO_* env vars."""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

DB_PATH = Path(os.environ.get("MAO_DB_PATH", _ROOT / "data" / "mao.db"))
HOST = os.environ.get("MAO_HOST", "127.0.0.1")
PORT = int(os.environ.get("MAO_PORT", "8000"))

# Field limits (UTF-8 bytes). List limits apply to the sum of all items.
GOAL_MAX_BYTES = 150
CONTEXT_MAX_BYTES = 600
CONSTRAINTS_MAX_BYTES = 300
ACCEPTANCE_CRITERIA_MAX_BYTES = 500
ASSIGNEE_MAX_BYTES = 64

LIST_MAX_ITEMS = 20
INPUT_FILES_MAX_ITEMS = 50
