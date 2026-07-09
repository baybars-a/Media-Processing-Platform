"""The one place a TaskDispatch becomes a broker message.

Uses send_task (by name) rather than importing task functions, so the API
process never imports processor code or, later, ML dependencies.
"""

from dataclasses import dataclass

from celery import Celery

from media_platform.services.pipeline import TaskDispatch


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


def enqueue_all(queue: CeleryTaskQueue, dispatches: list[TaskDispatch]) -> None:
    for dispatch in dispatches:
        queue.enqueue(dispatch)
