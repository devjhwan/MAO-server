"""Task board domain logic, split by concern:

common    constants, clock, small helpers
queries   reading tasks, board, history (effective priority)
graph     writing rows, dependency checks, the WAITING/PAUSED invariant
projects  project registry
tasks     create / update / delete tasks
workflow  status changes, review stage, breaker, claims, leases
dispatcher  on/off switch and heartbeat of the worker dispatcher
"""

from app.service.dispatcher import dispatcher_heartbeat, get_dispatcher, set_dispatcher
from app.service.graph import reconcile
from app.service.projects import create_project, delete_project, get_project, list_projects, update_project
from app.service.queries import board, get_task, list_events, list_tasks, task_history
from app.service.tasks import create_task, delete_task, update_task
from app.service.workflow import change_status, claim_next, expire_leases, heartbeat

__all__ = [
    "board", "change_status", "dispatcher_heartbeat", "get_dispatcher", "set_dispatcher", "claim_next", "create_project", "create_task", "delete_project",
    "delete_task", "expire_leases", "get_project", "get_task", "heartbeat", "list_events",
    "list_projects", "list_tasks", "reconcile", "task_history", "update_project", "update_task",
]
