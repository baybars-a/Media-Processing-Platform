"""Celery application. Semantics per ADR-0002: at-least-once delivery
(acks_late), no result backend (PostgreSQL is the status store, ADR-0004),
explicit per-task queue routing."""

import logging
import os
import sys

from celery import Celery
from celery.signals import (
    beat_init,
    setup_logging,
    worker_init,
    worker_process_init,
    worker_ready,
    worker_shutdown,
)

from media_platform.core.config import get_settings
from media_platform.core.logging import configure_logging
from media_platform.core.tracing import (
    configure_tracing,
    reset_tracing_after_fork,
    shutdown_tracing,
)
from media_platform.db.session import dispose_engine
from media_platform.models.enums import TaskName
from media_platform.services import pipeline


def create_celery_app() -> Celery:
    settings = get_settings()
    app = Celery("media_platform", broker=settings.redis_url)
    app.conf.update(
        # A task is acknowledged only after it finishes; a crashed worker's
        # task is redelivered. This is why every task must be idempotent.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        # Long-running tasks: never hoard messages while other workers idle.
        worker_prefetch_multiplier=1,
        # No result backend: job state lives in PostgreSQL (ADR-0004).
        task_ignore_result=True,
        # Must exceed the longest legitimate task, or Redis re-delivers a task
        # that is still running (classic Celery/Redis footgun). If it fires
        # anyway, JobService.start_task treats the redelivery as a takeover.
        broker_transport_options={"visibility_timeout": settings.celery_visibility_timeout_seconds},
        # Explicit rather than inherited: Celery 6 flips this default and warns
        # on every worker boot until it is stated. Retrying at startup is what
        # we want — a worker that outraces Redis should wait, not crash-loop.
        broker_connection_retry_on_startup=True,
        task_routes={
            pipeline.celery_task_name(name): {"queue": queue}
            for name, queue in pipeline.QUEUE_FOR_TASK.items()
        }
        | {"maintenance.*": {"queue": "default"}},
        task_default_queue="default",
        timezone="UTC",
        worker_hijack_root_logger=False,
        # Housekeeping cadence (Celery beat runs as its own deployment).
        beat_schedule={
            "reconcile-stuck-tasks": {
                "task": "maintenance.reconcile_stuck_tasks",
                "schedule": settings.reconcile_interval_seconds,
            },
            "expire-stale-uploads": {
                "task": "maintenance.expire_stale_uploads",
                "schedule": settings.upload_expiry_interval_seconds,
            },
        },
    )
    return app


celery_app = create_celery_app()

# Registers tasks on celery_app (imports have side effects by design).
import media_platform.worker.tasks.maintenance  # noqa: E402
import media_platform.worker.tasks.pipeline_tasks  # noqa: E402,F401


@worker_init.connect
def _configure_worker_tracing(**_: object) -> None:
    """Configure tracing in the process that will actually execute tasks.

    This has to be worker_init, not worker_process_init: the latter is a
    PREFORK-ONLY signal, dispatched in each forked child. Under --pool=threads
    or solo there are no children, so it never fires at all — and this
    deployment runs threads everywhere by design (ADR-0001), which meant the
    workers silently ran untraced while beat and the API traced fine. The
    symptom was not an error; the worker simply never appeared in the trace UI,
    and every job's trace stopped at the queue.

    worker_init fires once in the main process for every pool type, before any
    task runs and before the engine is built (SQLAlchemy instrumentation
    patches engine creation, so it must come first).
    """
    configure_tracing(service_name=_worker_service_name())


@worker_process_init.connect
def _reset_child_process_state(**_: object) -> None:
    """Prefork children only: rebuild what does not survive a fork.

    The connection pool is socket-backed and the span exporter is
    thread-backed; neither is usable in a child. Both are dropped and rebuilt
    rather than inherited. A no-op under the threads pool, which never forks.
    """
    dispose_engine()
    reset_tracing_after_fork()
    configure_tracing(service_name=_worker_service_name())


@beat_init.connect
def _configure_beat_tracing(**_: object) -> None:
    # beat is a producer, not a consumer, so none of the worker_* signals fire
    # for it. It still publishes — the reconciliation sweep's re-dispatches
    # originate here — and an unconfigured producer emits messages with no
    # trace context, making re-dispatched work untraceable.
    configure_tracing(service_name=_worker_service_name())


@worker_shutdown.connect
def _flush_traces(**_: object) -> None:
    # Warm shutdown finishes in-flight tasks; their spans must outlive the
    # process that produced them, or the traces for a rolling deploy — the
    # ones you actually want when a deploy looks slow — are the ones lost.
    shutdown_tracing()


def _worker_service_name() -> str:
    """Name this process after the queues it consumes.

    Every worker deployment runs the same image, so a single "worker" service
    name would collapse worker-media, worker-transcription and worker-analysis
    into one row in the trace UI — hiding precisely the per-pool distinction
    the whole one-deployment-per-queue design (ADR-0001) exists to make.
    """
    settings = get_settings()
    queues = os.environ.get("CELERY_QUEUES") or _queues_from_argv()
    return f"{settings.app_name}-worker-{queues}" if queues else f"{settings.app_name}-worker"


def _queues_from_argv() -> str:
    argv = sys.argv
    for flag in ("-Q", "--queues"):
        if flag in argv:
            index = argv.index(flag) + 1
            if index < len(argv):
                return argv[index].replace(",", "-")
    return "beat" if "beat" in argv else ""


@worker_ready.connect
def _start_metrics(**_: object) -> None:
    from media_platform.worker.metrics import start_metrics_server

    start_metrics_server()


@setup_logging.connect
def _configure_worker_logging(**_: object) -> None:
    configure_logging(json_output=get_settings().log_json, level=logging.INFO)


def all_queue_names() -> list[str]:
    return sorted({*pipeline.QUEUES, "default"})


assert set(pipeline.QUEUE_FOR_TASK) == set(TaskName), "every task must have an explicit route"
