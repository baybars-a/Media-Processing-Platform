"""Task/job state machines (ADR-0004). Every status write in the system goes
through `transition_task` — there is deliberately no other place that assigns
`task.status`, so an illegal transition cannot be written silently."""

from media_platform.db.base import utcnow
from media_platform.models.enums import JobStatus, TaskStatus
from media_platform.models.task import Task
from media_platform.services.exceptions import IllegalTransitionError

_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    # RUNNING -> QUEUED is a retry.
    TaskStatus.RUNNING: frozenset(
        {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.QUEUED, TaskStatus.CANCELLED}
    ),
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}

TERMINAL_TASK_STATUSES = frozenset({TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED})


def transition_task(task: Task, to: TaskStatus) -> None:
    if to not in _TASK_TRANSITIONS[task.status]:
        raise IllegalTransitionError(
            f"task {task.name.value}: cannot transition {task.status.value} -> {to.value}"
        )
    now = utcnow()
    task.status = to
    if to is TaskStatus.QUEUED:
        task.queued_at = now
    elif to is TaskStatus.RUNNING:
        task.started_at = now
    elif to in TERMINAL_TASK_STATUSES:
        task.finished_at = now


def derive_job_status(task_statuses: list[TaskStatus]) -> JobStatus:
    """Job status is a pure function of its tasks' statuses — never stored
    independently, so it cannot drift (ADR-0004)."""
    statuses = set(task_statuses)
    if TaskStatus.FAILED in statuses:
        return JobStatus.FAILED
    if TaskStatus.CANCELLED in statuses:
        return JobStatus.CANCELLED
    if statuses == {TaskStatus.SUCCEEDED}:
        return JobStatus.SUCCEEDED
    if TaskStatus.RUNNING in statuses or TaskStatus.SUCCEEDED in statuses:
        return JobStatus.RUNNING
    return JobStatus.QUEUED


def job_is_settled(task_statuses: list[TaskStatus]) -> bool:
    """True when no task can make further progress (nothing queued/running and
    nothing pending that could still be dispatched after a failure halt)."""
    return all(s in TERMINAL_TASK_STATUSES for s in task_statuses)
