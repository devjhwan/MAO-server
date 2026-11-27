"""Reading tasks, the board and history."""

import json
import sqlite3
from typing import Any

from board.errors import ApiError
from board.models import Priority, Status
from board.service.common import DONE, JSON_FIELDS, PRIORITIES, PRIORITY_RANK, ph


def effective_priorities(conn: sqlite3.Connection) -> dict[str, tuple[int, str | None]]:
    """task id -> (effective priority rank, id of the task it was inherited from or None).

    A task not DONE inherits the highest priority of any unfinished task that
    waits on it, transitively. The graph is acyclic (enforced on write).
    """
    info = {
        r["id"]: (r["status"], PRIORITY_RANK[r["priority"]])
        for r in conn.execute("SELECT id, status, priority FROM tasks")
    }
    waiters: dict[str, list[str]] = {}
    for tid, dep in conn.execute(
        "SELECT td.task_id, td.depends_on FROM task_depends td "
        "JOIN tasks t ON t.id = td.task_id ORDER BY t.num"
    ):
        waiters.setdefault(dep, []).append(tid)

    memo: dict[str, tuple[int, str]] = {}
    result: dict[str, tuple[int, str | None]] = {}
    for tid, (status, own) in info.items():
        if status == DONE.value:
            result[tid] = (own, None)
            continue
        # Iterative post-order DFS over the waiter graph (no recursion limit).
        stack = [(tid, False)]
        while stack:
            cur, expanded = stack.pop()
            if cur in memo:
                continue
            live = [w for w in waiters.get(cur, []) if info[w][0] != DONE.value]
            if not expanded:
                stack.append((cur, True))
                stack.extend((w, False) for w in live if w not in memo)
                continue
            memo[cur] = min([(info[cur][1], cur), *(memo[w] for w in live)], key=lambda x: x[0])
        rank, src = memo[tid]
        result[tid] = (rank, None if src == tid else src)
    return result


def hydrate(conn: sqlite3.Connection, rows: list[sqlite3.Row], with_effective: bool = True) -> list[dict[str, Any]]:
    """Rows -> task dicts. Effective priority needs a whole-graph pass, so
    internal callers that only mutate state skip it (with_effective=False)."""
    if not rows:
        return []
    effective = effective_priorities(conn) if with_effective else {}
    ids = [r["id"] for r in rows]
    depends: dict[str, list[str]] = {i: [] for i in ids}
    dependents: dict[str, list[str]] = {i: [] for i in ids}
    for tid, dep in conn.execute(
        f"SELECT task_id, depends_on FROM task_depends WHERE task_id IN ({ph(len(ids))}) "
        "ORDER BY task_id, position", ids,
    ):
        depends[tid].append(dep)
    for tid, dep in conn.execute(
        f"SELECT td.task_id, td.depends_on FROM task_depends td JOIN tasks t ON t.id = td.task_id "
        f"WHERE td.depends_on IN ({ph(len(ids))}) ORDER BY t.num", ids,
    ):
        dependents[dep].append(tid)

    tasks = []
    for row in rows:
        task = dict(row)
        del task["num"]
        for f in JSON_FIELDS:
            task[f] = json.loads(task[f])
        task["depends"], task["dependents"] = depends[task["id"]], dependents[task["id"]]
        if with_effective:
            rank, src = effective[task["id"]]
            task["effective_priority"], task["effective_priority_from"] = PRIORITIES[rank].value, src
        tasks.append(task)
    return tasks


def load(conn: sqlite3.Connection, task_id: str, with_effective: bool = False) -> dict[str, Any]:
    """One task; without effective priority unless asked (internal state changes)."""
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"task {task_id} not found")
    return hydrate(conn, [row], with_effective)[0]


def get_task(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    return load(conn, task_id, with_effective=True)


def list_tasks(
    conn: sqlite3.Connection,
    status: Status | None = None,
    assignee: str | None = None,
    priority: Priority | None = None,
    reviewer: str | None = None,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    filters = {
        "project_id": project_id, "reviewer": reviewer, "assignee": assignee,
        "status": status.value if status else None, "priority": priority.value if priority else None,
    }
    given = {k: v for k, v in filters.items() if v is not None}
    where = " WHERE " + " AND ".join(f"{k} = ?" for k in given) if given else ""
    return hydrate(conn, conn.execute(f"SELECT * FROM tasks{where} ORDER BY num", list(given.values())).fetchall())


def board(conn: sqlite3.Connection, project_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Columns by status; within a column, highest effective priority first, then oldest."""
    columns: dict[str, list[dict[str, Any]]] = {s.value: [] for s in Status}
    for task in sorted(list_tasks(conn, project_id=project_id), key=lambda t: PRIORITY_RANK[t["effective_priority"]]):
        columns[task["status"]].append(task)
    return columns


def _event(row: sqlite3.Row) -> dict[str, Any]:
    ev = dict(row)
    ev["changes"] = json.loads(ev["changes"])
    ev["meta"] = json.loads(ev["meta"]) if ev["meta"] else None
    return ev


def task_history(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
    if not rows:
        load(conn, task_id)  # 404 if the task never existed
    return [_event(r) for r in rows]


def list_events(conn: sqlite3.Connection, after: int = 0, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM task_events WHERE id > ?", [after]
    if task_id is not None:
        sql += " AND task_id = ?"
        params.append(task_id)
    return [_event(r) for r in conn.execute(sql + " ORDER BY id LIMIT ?", [*params, limit])]
