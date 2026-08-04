"""Pipeline task definitions: thin Celery wrappers around a shared runner.

The runner owns the lifecycle protocol (ADR-0004/0006):

  claim (QUEUED->RUNNING, or takeover)  ->  processor runs in a scratch dir
  ->  produced files uploaded to deterministic keys  ->  one transaction:
  SUCCEEDED + asset rows + dispatch of unblocked tasks  ->  commit  ->
  enqueue.

Failure mapping: TransientTaskError retries with backoff while attempts
remain; ProcessingFailedError (and anything unexpected) fails permanently and
cancels downstream tasks. Uploads happen *before* the success transaction so a
crash between them re-runs the task and overwrites the same keys — idempotent
by key design, never duplicated.
"""

import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import structlog
from opentelemetry import trace

from media_platform.core.logging import get_logger
from media_platform.core.tracing import get_tracer, record_exception
from media_platform.db.session import session_scope
from media_platform.models.enums import TaskName
from media_platform.services import pipeline
from media_platform.services.exceptions import TransientTaskError
from media_platform.services.job_service import AssetOutput, JobService
from media_platform.storage import keys
from media_platform.storage.object_storage import get_object_storage
from media_platform.worker.celery_app import celery_app
from media_platform.worker.metrics import TASK_DURATION, TASK_EXECUTIONS
from media_platform.worker.processors import PROCESSORS
from media_platform.worker.processors.contract import ProcessorInput, ProcessorResult
from media_platform.worker.queueing import CeleryTaskQueue, enqueue_all

logger = get_logger(__name__)
tracer = get_tracer(__name__)

_RETRY_BACKOFF_SECONDS = (5, 30, 120)


def _claim(row_id: UUID) -> tuple[int, UUID, str, str] | None:
    """First transaction: claim the task; capture what the processor needs."""
    with session_scope() as session:
        task = JobService(session).start_task(row_id)
        if task is None:
            return None
        video = task.job.video
        return task.attempts, video.id, video.storage_key, video.content_type


def _execute(
    name: TaskName, video_id: UUID, raw_key: str, content_type: str
) -> tuple[ProcessorResult, tuple[AssetOutput, ...]]:
    """Run the processor in a scratch dir that outlives nothing.

    Split into `processor.run` and `storage.upload` spans because they are the
    two candidates for "where did the time go" and they have entirely different
    fixes: slow processing wants more or bigger workers, slow uploads want a
    closer bucket or fewer bytes. Aggregate stage duration cannot tell them
    apart — TASK_DURATION covers both — so the trace is what distinguishes them.
    """
    storage = get_object_storage()
    with tempfile.TemporaryDirectory(prefix=f"task-{name.value}-") as tmp:
        inp = ProcessorInput(
            video_id=video_id,
            raw_key=raw_key,
            content_type=content_type,
            workdir=Path(tmp),
            storage=storage,
        )
        with tracer.start_as_current_span(f"processor.{name.value}") as span:
            span.set_attribute("media_platform.task_name", name.value)
            span.set_attribute("media_platform.video_id", str(video_id))
            result = PROCESSORS[name](inp)
            span.set_attribute("media_platform.assets_produced", len(result.assets))

        # Upload before the success transaction, inside the tempdir's lifetime.
        outputs = []
        for produced in result.assets:
            key = keys.asset_key(video_id, produced.kind)
            size_bytes = produced.path.stat().st_size
            with tracer.start_as_current_span("storage.upload") as span:
                span.set_attribute("media_platform.asset_kind", produced.kind.value)
                span.set_attribute("media_platform.storage_key", key)
                span.set_attribute("media_platform.size_bytes", size_bytes)
                storage.upload_file(
                    src=str(produced.path),
                    key=key,
                    content_type=keys.ASSET_CONTENT_TYPES[produced.kind],
                )
            outputs.append(
                AssetOutput(
                    kind=produced.kind,
                    storage_key=key,
                    size_bytes=size_bytes,
                    meta=produced.meta,
                )
            )
        return result, tuple(outputs)


def _run(celery_self: Any, name: TaskName, task_row_id: str) -> None:
    row_id = UUID(task_row_id)
    structlog.contextvars.bind_contextvars(task_name=name.value, task_row_id=task_row_id)
    try:
        claimed = _claim(row_id)
        if claimed is None:
            logger.warning("task_claim_dropped")  # missing, duplicate, or dead-takeover
            TASK_EXECUTIONS.labels(task=name.value, outcome="dropped").inc()
            return
        attempt, video_id, raw_key, content_type = claimed
        structlog.contextvars.bind_contextvars(video_id=str(video_id), attempt=attempt)
        # Attributes chosen to be searchable: "show me every attempt > 1" and
        # "show me everything for this video" are the two questions asked when
        # a specific job misbehaves, and neither is answerable from a span name.
        span = trace.get_current_span()
        span.set_attribute("media_platform.task_name", name.value)
        span.set_attribute("media_platform.task_row_id", task_row_id)
        span.set_attribute("media_platform.video_id", str(video_id))
        span.set_attribute("media_platform.attempt", attempt)
        logger.info("task_started")
        started = time.perf_counter()

        try:
            result, outputs = _execute(name, video_id, raw_key, content_type)
        except TransientTaskError as exc:
            record_exception(span, exc)
            with session_scope() as session:
                should_retry = JobService(session).retry_task(row_id, str(exc))
            if should_retry:
                TASK_EXECUTIONS.labels(task=name.value, outcome="retried").inc()
                backoff = _RETRY_BACKOFF_SECONDS[min(attempt - 1, len(_RETRY_BACKOFF_SECONDS) - 1)]
                logger.warning("task_retrying", error=str(exc), countdown=backoff)
                raise celery_self.retry(exc=exc, countdown=backoff, max_retries=None) from exc
            TASK_EXECUTIONS.labels(task=name.value, outcome="failed").inc()
            logger.error("task_failed_retries_exhausted", error=str(exc))
            return
        except Exception as exc:
            record_exception(span, exc)
            with session_scope() as session:
                JobService(session).fail_task(row_id, f"{type(exc).__name__}: {exc}")
            TASK_EXECUTIONS.labels(task=name.value, outcome="failed").inc()
            logger.exception("task_failed_permanently")
            return

        with session_scope() as session:
            dispatches = JobService(session).complete_task(
                row_id,
                outputs=outputs,
                video_duration_seconds=result.video_duration_seconds,
            )
        TASK_EXECUTIONS.labels(task=name.value, outcome="succeeded").inc()
        TASK_DURATION.labels(task=name.value).observe(time.perf_counter() - started)
        # Enqueue only after the commit above; see JobService docstring.
        enqueue_all(CeleryTaskQueue(celery_app), dispatches)
        logger.info(
            "task_succeeded",
            assets=[o.kind.value for o in outputs],
            unblocked=[d.celery_name for d in dispatches],
        )
    finally:
        structlog.contextvars.clear_contextvars()


def _register(name: TaskName) -> None:
    @celery_app.task(bind=True, name=pipeline.celery_task_name(name))
    def _task(self: Any, task_row_id: str, _name: TaskName = name) -> None:
        _run(self, _name, task_row_id)


for _name in TaskName:
    _register(_name)
