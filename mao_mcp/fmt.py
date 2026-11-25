"""Compact text rendering of tasks/events for agent context."""

import json
from typing import Any

STATUSES = ("WAITING", "TODO", "IN_PROGRESS", "REVIEW", "PAUSED", "DONE")

# Fields an agent needs to do the work. lease_id is never shown to the LLM.
WORKER_FIELDS = (
    "id", "status", "priority", "goal", "context", "input_files", "constraints",
    "acceptance_criteria", "depends", "artifacts", "review_notes", "review_rejected_count",
)
SHOWN_IF_SET = ("review_notes", "review_rejected_count")  # only after a rejection
HIDDEN_FIELDS = ("lease_id",)


def priority_tag(t: dict[str, Any]) -> str:
    eff = t.get("effective_priority") or t.get("priority")
    src = t.get("effective_priority_from")
    return f"[{eff} via {src}]" if src else f"[{eff}]"


def task_line(t: dict[str, Any], with_status: bool = False) -> str:
    project = f" <{p}>" if (p := t.get("project_id")) else ""
    status = f" {t['status']}" if with_status else ""
    rejected = f" (rejected {n}x)" if (n := t.get("review_rejected_count")) else ""
    return f"{t['id']}{project}{status} {priority_tag(t)} {t.get('assignee')}: {t['goal']}{rejected}"


# Project context a worker gets with every task (id/version/timestamps are noise).
PROJECT_FIELDS = (
    "id", "name", "repo_path", "default_branch", "context", "setup", "test_command", "conventions",
)


def project_view(p: dict[str, Any]) -> dict[str, Any]:
    return {k: p.get(k) for k in PROJECT_FIELDS if p.get(k) not in (None, "", [])}


def project_line(p: dict[str, Any]) -> str:
    return f"{p['id']}: {p['name']} ({p['repo_path']})"


def project_list(projects: list[dict[str, Any]]) -> str:
    if not projects:
        return "(no projects)"
    return "\n".join(project_line(p) for p in projects)


def full_project(p: dict[str, Any]) -> str:
    return json.dumps(p, ensure_ascii=False, indent=1)


DEPENDENCY_FIELDS = ("id", "status", "assignee", "goal", "artifacts")


def dependency_summary(t: dict[str, Any]) -> dict[str, Any]:
    return {k: t.get(k) for k in DEPENDENCY_FIELDS}


def worker_task(
    t: dict[str, Any],
    depends_results: list[dict[str, Any]] | None = None,
    project: dict[str, Any] | None = None,
) -> str:
    """Task view for a worker. `depends_results` summarizes the tasks in `depends`
    (e.g. a reviewer needs the branch in the coder task's artifacts); `project` is
    the project's shared context (setup, test command, conventions)."""
    view: dict[str, Any] = {}
    for k in WORKER_FIELDS:
        if k in SHOWN_IF_SET and not t.get(k):
            continue
        if k == "priority":
            view[k] = t.get("effective_priority") or t.get("priority")
            if t.get("effective_priority_from"):
                view["priority_inherited_from"] = t["effective_priority_from"]
        else:
            view[k] = t.get(k)
    if depends_results:
        view["depends_results"] = depends_results
    if project:
        view["project"] = project
    return json.dumps(view, ensure_ascii=False, indent=1)


def full_task(t: dict[str, Any]) -> str:
    view = {k: v for k, v in t.items() if k not in HIDDEN_FIELDS}
    return json.dumps(view, ensure_ascii=False, indent=1)


def task_list(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        return "(no tasks)"
    return "\n".join(task_line(t, with_status=True) for t in tasks)


def board(b: dict[str, list[dict[str, Any]]]) -> str:
    out = []
    for status in STATUSES:
        tasks = b.get(status, [])
        out.append(f"{status} ({len(tasks)})")
        out.extend(f"  {task_line(t)}" for t in tasks)
    return "\n".join(out)


def _changes(changes: dict[str, list[Any]]) -> str:
    parts = []
    for field, pair in changes.items():
        old, new = (pair + [None, None])[:2]
        parts.append(f"{field} {_short(old)}->{_short(new)}")
    return ", ".join(parts)


def _short(v: Any) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 60 else s[:57] + "..."


def event_line(e: dict[str, Any]) -> str:
    line = f"#{e['id']} {e['at']} {e['task_id']} {e['type']}"
    if e.get("actor"):
        line += f" by {e['actor']}"
    if e.get("changes"):
        line += f": {_changes(e['changes'])}"
    meta = {k: v for k, v in (e.get("meta") or {}).items() if k not in HIDDEN_FIELDS and k != "lease_expires_at"}
    if meta:
        line += f" {json.dumps(meta, ensure_ascii=False)}"
    return line


def dispatcher(d: dict[str, Any]) -> str:
    switch = "ON" if d["enabled"] else "OFF"
    proc = f"running (last report {d['last_seen']})" if d["alive"] else "NOT RUNNING (no dispatcher process reporting)"
    lines = [f"Dispatcher switch: {switch}; process: {proc}"]
    if d.get("updated_by"):
        lines.append(f"switch last changed {d['updated_at']} by {d['updated_by']}")
    workers = d.get("workers") or []
    lines.append(f"workers running: {len(workers)}")
    lines += [f"  {w['instance']} <{w['project_id']}> {w['role']} (pid {w['pid']})" for w in workers]
    return "\n".join(lines)
