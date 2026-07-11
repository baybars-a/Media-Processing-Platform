"""Housekeeping sweeps, run periodically by Celery beat on the default queue.

The reconciliation sweep is the second half of ADR-0006's ordering contract:
state is committed before messages are sent, so a crash (or Redis wipe) can
leave rows QUEUED/RUNNING with no message behind them. The sweep finds those
rows and re-dispatches them; the delivery-side semantics (duplicate drop,
bounded takeover — JobService.start_task) make re-dispatch safe even when the
original message was NOT actually lost. The queue stays lossy transport over
a durable ledger (ADR-0002).

Sweeps only touch timestamps, never task status — no job-lock choreography
needed here.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger
from media_platform.db.base import utcnow
from media_platform.models.enums import JobStatus, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.services import pipeline
from media_platform.services.pipeline import TaskDispatch

logger = get_logger(__name__)


@dataclass
class MaintenanceService:
    session: Session

    def reconcile_stuck_tasks(self, now: datetime | None = None) -> list[TaskDispatch]:
        """Re-dispatch tasks whose broker message is presumed lost.

        - QUEUED past stuck_queued_seconds: the enqueue after commit never
          happened, or the broker lost the message before any worker saw it.
        - RUNNING past visibility timeout + grace: normal worker death is
          already healed by redelivery/takeover, so a row still RUNNING this
          long means the message itself is gone (e.g. Redis restart).

        Only tasks of still-active jobs are considered; queued_at is bumped so
        a resurrected task isn't re-swept every interval.
        """
        now = now or utcnow()
        settings = get_settings()
        stuck = self.session.scalars(
            select(Task)
            .join(Job, Task.job_id == Job.id)
            .where(
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                (
                    (Task.status == TaskStatus.QUEUED)
                    & (Task.queued_at < now - timedelta(seconds=settings.stuck_queued_seconds))
                )
                | (
                    (Task.status == TaskStatus.RUNNING)
                    & (Task.started_at < now - timedelta(seconds=settings.stuck_running_seconds))
                ),
            )
            .with_for_update(of=Task, skip_locked=True)
        ).all()

        dispatches = []
        for task in stuck:
            logger.warning(
                "reconciling_stuck_task",
                task_row_id=str(task.id),
                task_name=task.name.value,
                status=task.status.value,
                attempts=task.attempts,
            )
            task.queued_at = now
            task.celery_task_id = str(uuid4())
            dispatches.append(
                TaskDispatch(
                    task_row_id=task.id,
                    celery_name=pipeline.celery_task_name(task.name),
                    queue=pipeline.QUEUE_FOR_TASK[task.name],
                    celery_task_id=task.celery_task_id,
                )
            )
        return dispatches

    def repair_settled_jobs(self) -> int:
        """Fix jobs whose stored status disagrees with their tasks: still
        'queued'/'running' although every task is terminal. Normal operation
        never produces this (status updates share the task's transaction,
        ADR-0004) — it exists to heal rows written by since-fixed bugs, found
        in practice when the Milestone 6 dashboard surfaced a zombie job from
        before the Milestone 2 lock-ordering fix."""
        from media_platform.services.job_service import JobService
        from media_platform.services.state_machine import TERMINAL_TASK_STATUSES

        inconsistent = self.session.scalars(
            select(Job.id).where(
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                ~select(Task.id)
                .where(Task.job_id == Job.id, Task.status.not_in(TERMINAL_TASK_STATUSES))
                .exists(),
                select(Task.id).where(Task.job_id == Job.id).exists(),
            )
        ).all()
        job_service = JobService(self.session)
        for job_id in inconsistent:
            repaired = job_service.resync_job(job_id)
            logger.warning(
                "repaired_inconsistent_job",
                job_id=str(job_id),
                new_status=repaired.status.value,
            )
        return len(inconsistent)

    def expire_stale_uploads(self, now: datetime | None = None) -> int:
        """Soft-delete videos whose presigned upload was never completed.
        The client vanished; the row (and any partial object) is garbage."""
        now = now or utcnow()
        cutoff = now - timedelta(seconds=get_settings().upload_expiry_seconds)
        stale = self.session.scalars(
            select(Video).where(
                Video.status == VideoStatus.PENDING_UPLOAD,
                Video.created_at < cutoff,
                Video.deleted_at.is_(None),
            )
        ).all()
        for video in stale:
            video.deleted_at = now
        if stale:
            logger.info("expired_stale_uploads", count=len(stale))
        return len(stale)
