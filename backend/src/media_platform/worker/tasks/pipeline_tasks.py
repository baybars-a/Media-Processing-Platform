"""Pipeline task definitions: thin Celery wrappers around a shared runner.

The runner owns the lifecycle protocol (ADR-0004/0006):
  QUEUED -> RUNNING -> processor() -> SUCCEEDED, then enqueue whatever the
  success unblocked. TransientTaskError retries with backoff while attempts
  remain; anything else fails the task and cancels its downstream.

Milestone 2: processors are placeholders (see worker/processors/placeholder.py);
ffmpeg and Whisper replace them in Milestones 3-4 without touching this file.
"""

from typing import Any
from uuid import UUID

import structlog

from media_platform.core.logging import get_logger
from media_platform.db.session import session_scope
from media_platform.models.enums import TaskName
from media_platform.services import pipeline
from media_platform.services.exceptions import TransientTaskError
from media_platform.services.job_service import JobService
from media_platform.worker.celery_app import celery_app
from media_platform.worker.processors import PROCESSORS
from media_platform.worker.queueing import CeleryTaskQueue, enqueue_all

logger = get_logger(__name__)

_RETRY_BACKOFF_SECONDS = (5, 30, 120)


def _run(celery_self: Any, name: TaskName, task_row_id: str) -> None:
    row_id = UUID(task_row_id)
    structlog.contextvars.bind_contextvars(task_name=name.value, task_row_id=task_row_id)
    try:
        with session_scope() as session:
            task = JobService(session).start_task(row_id)
            if task is None:
                # Message without a committed row: its transaction never
                # committed. Ack and drop (see JobService module docstring).
                logger.warning("task_row_missing_dropping_message")
                return
            attempt = task.attempts
            structlog.contextvars.bind_contextvars(job_id=str(task.job_id), attempt=attempt)

        logger.info("task_started")
        try:
            PROCESSORS[name](row_id)
        except TransientTaskError as exc:
            with session_scope() as session:
                should_retry = JobService(session).retry_task(row_id, str(exc))
            if should_retry:
                backoff = _RETRY_BACKOFF_SECONDS[min(attempt - 1, len(_RETRY_BACKOFF_SECONDS) - 1)]
                logger.warning("task_retrying", error=str(exc), countdown=backoff)
                raise celery_self.retry(exc=exc, countdown=backoff, max_retries=None) from exc
            logger.error("task_failed_retries_exhausted", error=str(exc))
            return
        except Exception as exc:
            with session_scope() as session:
                JobService(session).fail_task(row_id, f"{type(exc).__name__}: {exc}")
            logger.exception("task_failed_permanently")
            return

        with session_scope() as session:
            dispatches = JobService(session).complete_task(row_id)
        # Enqueue only after the commit above; see JobService docstring.
        enqueue_all(CeleryTaskQueue(celery_app), dispatches)
        logger.info("task_succeeded", unblocked=[d.celery_name for d in dispatches])
    finally:
        structlog.contextvars.clear_contextvars()


def _register(name: TaskName) -> None:
    @celery_app.task(bind=True, name=pipeline.celery_task_name(name))
    def _task(self: Any, task_row_id: str, _name: TaskName = name) -> None:
        _run(self, _name, task_row_id)


for _name in TaskName:
    _register(_name)
