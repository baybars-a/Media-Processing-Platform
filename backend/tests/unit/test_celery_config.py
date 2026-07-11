"""Regression tests for the Celery contract (ADR-0002): these settings ARE
the delivery semantics — changing one silently changes system behavior."""

from media_platform.models.enums import TaskName
from media_platform.services import pipeline
from media_platform.worker.celery_app import celery_app


def test_at_least_once_semantics_are_locked_in() -> None:
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_ignore_result is True  # DB is the truth (ADR-0004)


def test_every_pipeline_task_is_registered_and_routed() -> None:
    for name in TaskName:
        celery_name = pipeline.celery_task_name(name)
        assert celery_name in celery_app.tasks, f"{celery_name} not registered"
        assert celery_app.conf.task_routes[celery_name] == {"queue": pipeline.QUEUE_FOR_TASK[name]}


def test_maintenance_tasks_registered_and_scheduled() -> None:
    assert "maintenance.reconcile_stuck_tasks" in celery_app.tasks
    assert "maintenance.expire_stale_uploads" in celery_app.tasks
    assert celery_app.conf.task_routes["maintenance.*"] == {"queue": "default"}
    scheduled = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert scheduled == {
        "maintenance.reconcile_stuck_tasks",
        "maintenance.expire_stale_uploads",
    }
