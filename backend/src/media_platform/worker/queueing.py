"""The one place a TaskDispatch becomes a broker message.

Uses send_task (by name) rather than importing task functions, so the API
process never imports processor code or, later, ML dependencies.
"""

from dataclasses import dataclass

from celery import Celery

from media_platform.core.logging import get_logger
from media_platform.services.pipeline import TaskDispatch
from media_platform.worker.metrics import ENQUEUE_FAILURES

logger = get_logger(__name__)


@dataclass(frozen=True)
class CeleryTaskQueue:
    app: Celery

    def enqueue(self, dispatch: TaskDispatch, *, countdown: int = 0) -> None:
        self.app.send_task(
            dispatch.celery_name,
            args=[str(dispatch.task_row_id)],
            queue=dispatch.queue,
            task_id=dispatch.celery_task_id,
            countdown=countdown or None,
        )


def enqueue_all(queue: CeleryTaskQueue, dispatches: list[TaskDispatch]) -> int:
    """Send every dispatch, surviving a broker that is down. Returns the number
    actually sent.

    A dispatch only reaches this function after its row was COMMITTED as QUEUED
    (ADR-0006's ordering contract), so a send that fails here lands in precisely
    the state the reconciliation sweep was built to repair: a QUEUED row with no
    message behind it. Raising would be worse than useless — it would turn a
    self-healing condition into a client-visible 5xx, and, mid-loop, would skip
    the remaining siblings that might still have been sendable.

    Failures are counted so "the broker is refusing writes" is visible as a
    metric and an alert rather than as unexplained latency-to-first-task.
    """
    sent = 0
    for dispatch in dispatches:
        try:
            queue.enqueue(dispatch)
        except Exception:
            ENQUEUE_FAILURES.labels(queue=dispatch.queue).inc()
            logger.warning(
                "enqueue_failed_awaiting_reconciliation",
                task_row_id=str(dispatch.task_row_id),
                celery_name=dispatch.celery_name,
                queue=dispatch.queue,
                exc_info=True,
            )
            continue
        sent += 1
    return sent
