"""Wrapper settings, read only from environment variables (the LLM cannot change them)."""

import os
from dataclasses import dataclass
from typing import Mapping

ROLES = ("worker", "orchestrator")
LEASE_MIN_SECONDS = 10  # server limits (app/config.py)
LEASE_MAX_SECONDS = 86400


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    url: str = "http://127.0.0.1:8000"
    role: str = "worker"
    assignee: str | None = None
    project: str | None = None  # worker: claim only this project's tasks
    actor: str | None = None
    lease_seconds: int = 300
    token: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def get(name: str) -> str | None:
            value = env.get(name, "").strip()
            return value or None

        role = (get("MAO_ROLE") or "worker").lower()
        if role not in ROLES:
            raise ConfigError(f"MAO_ROLE must be one of {ROLES}, got {role!r}")
        assignee = get("MAO_ASSIGNEE")
        if role == "worker" and not assignee:
            raise ConfigError("MAO_ASSIGNEE is required when MAO_ROLE=worker")
        raw_lease = get("MAO_LEASE_SECONDS") or "300"
        try:
            lease_seconds = int(raw_lease)
        except ValueError:
            raise ConfigError(f"MAO_LEASE_SECONDS must be an integer, got {raw_lease!r}") from None
        if not LEASE_MIN_SECONDS <= lease_seconds <= LEASE_MAX_SECONDS:
            raise ConfigError(
                f"MAO_LEASE_SECONDS must be {LEASE_MIN_SECONDS}..{LEASE_MAX_SECONDS}, got {lease_seconds}"
            )
        # X-Actor: explicit, else the assignee, else the role name (orchestrator).
        actor = get("MAO_ACTOR") or assignee or role
        return cls(
            url=(get("MAO_URL") or cls.url).rstrip("/"),
            role=role,
            assignee=assignee,
            project=get("MAO_PROJECT"),
            actor=actor,
            lease_seconds=lease_seconds,
            token=get("MAO_TOKEN"),
        )
