"""Celery application. Semantics per ADR-0002: at-least-once delivery
(acks_late), no result backend (PostgreSQL is the status store, ADR-0004),
explicit per-task queue routing."""

import logging

from celery import Celery
from celery.signals import setup_logging, worker_process_init, worker_ready

from media_platform.core.config import get_settings
from media_platform.core.logging import configure_logging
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


@worker_process_init.connect
def _reset_db_pool(**_: object) -> None:
    # Prefork children must not share the parent's socket-backed pool.
    dispose_engine()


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
