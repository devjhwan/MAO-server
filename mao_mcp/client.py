"""Thin synchronous HTTP client for the MAO-server API."""

from typing import Any

import httpx

from mao_mcp.config import Settings


class MaoError(Exception):
    """An API error (`{"error": {...}}` body) or a transport failure.

    `status_code` is None for transport errors (server unreachable, timeout).
    """

    def __init__(
        self, code: str, message: str, status_code: int | None = None, **extra: Any
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra = extra

    @property
    def transient(self) -> bool:
        return self.status_code is None or self.status_code >= 500

    @classmethod
    def from_response(cls, r: httpx.Response) -> "MaoError":
        try:
            err = r.json().get("error")
        except ValueError:
            err = None
        if not isinstance(err, dict):
            text = r.text.strip()[:200] or r.reason_phrase
            return cls(f"HTTP_{r.status_code}", text, r.status_code)
        err = dict(err)
        code = str(err.pop("code", f"HTTP_{r.status_code}"))
        message = str(err.pop("message", ""))
        return cls(code, message, r.status_code, **err)

    def to_text(self) -> str:
        """Compact error text for a tool result."""
        lines = [f"ERROR {self.code}: {self.message}"]
        if "field" in self.extra:
            lines.append(f"field: {self.extra['field']}")
        if self.extra.get("pending"):
            lines.append(f"pending: {', '.join(self.extra['pending'])}")
        if "status" in self.extra:
            lines.append(f"task status: {self.extra['status']}")
        return "\n".join(lines)


class MaoClient:
    def __init__(self, settings: Settings, timeout: float = 15.0) -> None:
        headers = {}
        if settings.actor:
            headers["X-Actor"] = settings.actor
        if settings.token:
            headers["Authorization"] = f"Bearer {settings.token}"
        self._http = httpx.Client(base_url=settings.url, headers=headers, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Return parsed JSON, None for 204; raise MaoError otherwise."""
        try:
            r = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            # Class name only: OS error text can be localized/garbled and adds nothing for the agent.
            raise MaoError(
                "UNREACHABLE", f"cannot reach MAO server at {self._http.base_url} ({type(e).__name__})"
            ) from None
        if r.status_code == 204:
            return None
        if r.is_error:
            raise MaoError.from_response(r)
        return r.json()

    # --- endpoints ---

    def create_task(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/tasks", json=body)

    def list_tasks(self, **params: Any) -> list[dict[str, Any]]:
        return self.request("GET", "/tasks", params={k: v for k, v in params.items() if v is not None})

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self.request("GET", f"/tasks/{task_id}")

    def update_task(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("PATCH", f"/tasks/{task_id}", json=body)

    def change_status(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", f"/tasks/{task_id}/status", json=body)

    def claim_next(
        self, assignee: str, lease_seconds: int, project_id: str | None = None
    ) -> dict[str, Any] | None:
        body: dict[str, Any] = {"assignee": assignee, "lease_seconds": lease_seconds}
        if project_id:
            body["project_id"] = project_id
        return self.request("POST", "/tasks/claim-next", json=body)

    def heartbeat(self, task_id: str, lease_id: str, lease_seconds: int) -> dict[str, Any]:
        return self.request(
            "POST", f"/tasks/{task_id}/heartbeat",
            json={"lease_id": lease_id, "lease_seconds": lease_seconds},
        )

    def history(self, task_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/tasks/{task_id}/history")

    def events(self, after: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        return self.request("GET", "/events", params={"after": after, "limit": limit})

    def board(self, project_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
        return self.request("GET", "/board", params={"project_id": project_id} if project_id else None)

    def get_dispatcher(self) -> dict[str, Any]:
        return self.request("GET", "/dispatcher")

    def set_dispatcher(self, enabled: bool) -> dict[str, Any]:
        return self.request("PUT", "/dispatcher", json={"enabled": enabled})

    def list_projects(self) -> list[dict[str, Any]]:
        return self.request("GET", "/projects")

    def get_project(self, project_id: str) -> dict[str, Any]:
        return self.request("GET", f"/projects/{project_id}")

    def create_project(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/projects", json=body)

    def update_project(self, project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("PATCH", f"/projects/{project_id}", json=body)
