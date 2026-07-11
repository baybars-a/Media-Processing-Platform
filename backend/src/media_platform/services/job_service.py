"""Job orchestration: creates the task DAG and drives it via DB-backed
dispatch (ADR-0006).

Transaction/enqueue ordering contract (important):
  1. state transitions happen in the caller's transaction;
  2. the caller COMMITS;
  3. only then are the returned `TaskDispatch` envelopes sent to the broker.
If the process dies between 2 and 3, rows sit in QUEUED with no message —
the Milestone 5 reconciliation sweep re-enqueues them. The worker tolerates
the inverse (message without a committed row) by ack-and-drop.
"""

from dataclasses import dataclass, field
from typing import Any, ClassVar
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from media_platform.core.config import get_settings
from media_platform.db.base import utcnow
from media_platform.models.asset import Asset
from media_platform.models.enums import AssetKind, JobStatus, TaskName, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.services import pipeline
from media_platform.services.exceptions import (
    InvalidStateError,
    NotFoundError,
    TooManyActiveJobsError,
)
from media_platform.services.pipeline import TaskDispatch
from media_platform.services.state_machine import (
    TERMINAL_TASK_STATUSES,
    derive_job_status,
    job_is_settled,
    transition_task,
)


@dataclass(frozen=True)
class AssetOutput:
    """A task's produced artifact, already uploaded to its deterministic
    storage key; recorded in the same transaction as the task's SUCCEEDED
    transition so an asset row never exists without its completed task."""

    kind: AssetKind
    storage_key: str
    size_bytes: int
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class JobService:
    session: Session

    # Re-runnable states: never processed, done (reprocess), or failed (retry).
    _STARTABLE_VIDEO_STATUSES = (VideoStatus.UPLOADED, VideoStatus.READY, VideoStatus.FAILED)

    def create_job_for_video(self, video: Video) -> tuple[Job, list[TaskDispatch]]:
        if video.status not in self._STARTABLE_VIDEO_STATUSES:
            raise InvalidStateError(f"video cannot be processed while '{video.status.value}'")
        active = self.session.scalars(
            select(Job).where(
                Job.video_id == video.id,
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        ).first()
        if active is not None:
            raise InvalidStateError(f"job {active.id} is already active for this video")

        active_for_user = self.session.scalar(
            select(func.count())
            .select_from(Job)
            .join(Video, Job.video_id == Video.id)
            .where(
                Video.owner_id == video.owner_id,
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
        cap = get_settings().max_active_jobs_per_user
        if active_for_user is not None and active_for_user >= cap:
            raise TooManyActiveJobsError(
                f"limit of {cap} active jobs reached; wait for one to finish"
            )

        job = Job(video_id=video.id, pipeline_version=pipeline.PIPELINE_VERSION)
        self.session.add(job)
        self.session.flush()
        self.session.add_all(Task(job_id=job.id, name=name) for name in pipeline.DEPENDENCIES)
        self.session.flush()

        video.status = VideoStatus.PROCESSING
        return job, self._dispatch_ready(job)

    def get_job(self, job_id: UUID) -> Job:
        job = self.session.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"job {job_id} does not exist")
        return job

    def resync_job(self, job_id: UUID) -> Job:
        """Recompute a job's derived status from its tasks, under the job
        lock. Used by the consistency-repair sweep for rows whose stored
        status disagrees with their tasks (e.g. written before a bug fix)."""
        job = self.session.scalars(
            select(Job).where(Job.id == job_id).with_for_update()
        ).one_or_none()
        if job is None:
            raise NotFoundError(f"job {job_id} does not exist")
        return self._refresh_job(job)

    def cancel_job(self, job_id: UUID) -> Job:
        """Cooperative cancellation: PENDING/QUEUED tasks cancel now; a
        RUNNING task finishes its work but unblocks nothing (its completion
        finds no PENDING survivors to dispatch), and in-flight messages for
        cancelled rows are dropped by start_task. The job settles as
        CANCELLED and the video returns to 'uploaded' for a re-run."""
        job = self.session.scalars(
            select(Job).where(Job.id == job_id).with_for_update()
        ).one_or_none()
        if job is None:
            raise NotFoundError(f"job {job_id} does not exist")
        if job.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
            raise InvalidStateError(f"job is already '{job.status.value}'")
        for task in job.tasks:
            if task.status in (TaskStatus.PENDING, TaskStatus.QUEUED):
                transition_task(task, TaskStatus.CANCELLED)
        self._refresh_job(job)
        return job

    # -- worker-side transitions ------------------------------------------------

    def start_task(self, task_row_id: UUID) -> Task | None:
        """Claim a delivered task. Returns the task, or None meaning
        "acknowledge and drop the message". At-least-once delivery makes every
        branch here a real scenario, not defensive fluff:

        - row missing: the enqueueing transaction never committed;
        - terminal row: duplicate delivery after the task already settled;
        - RUNNING row: redelivery after the visibility timeout — the previous
          worker is presumed dead, so this delivery *takes over* (new attempt,
          bounded by max_attempts). If the old worker is in fact alive and
          slow, idempotent outputs and the job-row lock make the double
          execution converge.
        """
        locked = self._locked_task_and_job(task_row_id)
        if locked is None:
            return None
        task, job = locked
        if task.status in TERMINAL_TASK_STATUSES:
            return None
        if task.status is TaskStatus.RUNNING:
            if task.attempts >= task.max_attempts:
                self._fail(
                    task,
                    job,
                    f"worker lost mid-task; retries exhausted after {task.attempts} attempts",
                )
                return None
            task.attempts += 1
            task.started_at = utcnow()
            self._refresh_job(job)
            return task
        transition_task(task, TaskStatus.RUNNING)
        task.attempts += 1
        self._refresh_job(job)
        return task

    def complete_task(
        self,
        task_row_id: UUID,
        *,
        outputs: tuple[AssetOutput, ...] = (),
        video_duration_seconds: float | None = None,
    ) -> list[TaskDispatch]:
        """RUNNING -> SUCCEEDED. Records produced assets (upsert on storage
        key, so a re-executed task converges instead of duplicating) and any
        probed duration, then queues whatever the success unblocked — all in
        one transaction."""
        task, job = self._require_locked(task_row_id)
        transition_task(task, TaskStatus.SUCCEEDED)

        video = job.video
        if video_duration_seconds is not None and video.duration_seconds is None:
            video.duration_seconds = video_duration_seconds
        for output in outputs:
            self._upsert_asset(task, output)

        return self._dispatch_ready(job)

    def retry_task(self, task_row_id: UUID, error: str) -> bool:
        """RUNNING -> QUEUED if attempts remain; else permanent failure.
        Returns True when the caller should redeliver (celery retry)."""
        task, job = self._require_locked(task_row_id)
        if task.attempts >= task.max_attempts:
            self._fail(task, job, f"retries exhausted after {task.attempts} attempts: {error}")
            return False
        task.error = error
        transition_task(task, TaskStatus.QUEUED)
        self._refresh_job(job)
        return True

    def fail_task(self, task_row_id: UUID, error: str) -> None:
        """Permanent failure: RUNNING -> FAILED, downstream tasks CANCELLED."""
        task, job = self._require_locked(task_row_id)
        self._fail(task, job, error)

    # -- internals ---------------------------------------------------------------

    def _locked_task_and_job(self, task_row_id: UUID) -> tuple[Task, Job] | None:
        """Acquire the row locks every worker-side transition runs under.

        Why the job lock exists: two sibling tasks finishing concurrently each
        read the other's pre-commit status under READ COMMITTED and both write
        a stale derived job status — a lost update (found by the compose smoke
        test with a concurrency=2 worker; all tasks succeeded, job stuck
        'running').

        Lock order is JOB first, then task, everywhere — including _fail,
        which mutates dependent task rows while holding only the job lock.
        Task-first ordering would deadlock against it. job_id is read unlocked
        first, which is safe because it is immutable after insert. The job's
        task collection is loaded only after the lock is granted, so it
        observes the previous lock holder's committed transitions.
        """
        job_id = self.session.execute(
            select(Task.job_id).where(Task.id == task_row_id)
        ).scalar_one_or_none()
        if job_id is None:
            return None
        job = self.session.scalars(select(Job).where(Job.id == job_id).with_for_update()).one()
        # Task lock still matters: it serializes a duplicate delivery racing
        # the original execution of the same task.
        task = self.session.scalars(
            select(Task).where(Task.id == task_row_id).with_for_update()
        ).one()
        return task, job

    def _require_locked(self, task_row_id: UUID) -> tuple[Task, Job]:
        locked = self._locked_task_and_job(task_row_id)
        if locked is None:
            raise NotFoundError(f"task {task_row_id} vanished mid-flight")
        return locked

    def _fail(self, task: Task, job: Job, error: str) -> None:
        task.error = error
        transition_task(task, TaskStatus.FAILED)
        for name in pipeline.transitive_dependents(task.name):
            dependent = self._task_by_name(job, name)
            if dependent.status in (TaskStatus.PENDING, TaskStatus.QUEUED):
                transition_task(dependent, TaskStatus.CANCELLED)
        self._refresh_job(job)

    def _upsert_asset(self, task: Task, output: AssetOutput) -> None:
        existing = self.session.scalars(
            select(Asset).where(Asset.storage_key == output.storage_key)
        ).first()
        if existing is not None:
            existing.task_id = task.id
            existing.size_bytes = output.size_bytes
            existing.meta = output.meta
            return
        self.session.add(
            Asset(
                video_id=task.job.video_id,
                task_id=task.id,
                kind=output.kind,
                storage_key=output.storage_key,
                size_bytes=output.size_bytes,
                meta=output.meta,
            )
        )

    def _task_by_name(self, job: Job, name: TaskName) -> Task:
        for t in job.tasks:
            if t.name is name:
                return t
        raise NotFoundError(f"job {job.id} has no task '{name.value}'")

    def _dispatch_ready(self, job: Job) -> list[TaskDispatch]:
        dispatches = []
        for task in pipeline.ready_tasks(job.tasks):
            transition_task(task, TaskStatus.QUEUED)
            task.celery_task_id = str(uuid4())
            dispatches.append(
                TaskDispatch(
                    task_row_id=task.id,
                    celery_name=pipeline.celery_task_name(task.name),
                    queue=pipeline.QUEUE_FOR_TASK[task.name],
                    celery_task_id=task.celery_task_id,
                )
            )
        self._refresh_job(job)
        return dispatches

    _VIDEO_STATUS_FOR_SETTLED_JOB: ClassVar[dict[JobStatus, VideoStatus]] = {
        JobStatus.SUCCEEDED: VideoStatus.READY,
        JobStatus.FAILED: VideoStatus.FAILED,
        # Cancelled processing leaves a perfectly good upload: re-runnable.
        JobStatus.CANCELLED: VideoStatus.UPLOADED,
    }

    def _refresh_job(self, job: Job) -> Job:
        """Recompute derived job (and video) status in the same transaction as
        the task transition that triggered it (ADR-0004). Caller must hold the
        job row lock (_locked_task_and_job) except during initial job creation.

        The video's status changes only when the job SETTLES (no task can
        still make progress) — a job that turns FAILED/CANCELLED while a
        parallel branch is mid-flight must not stamp the video early."""
        statuses = [t.status for t in job.tasks]
        job.status = derive_job_status(statuses)
        if job.status in self._VIDEO_STATUS_FOR_SETTLED_JOB and job_is_settled(statuses):
            if job.finished_at is None:
                job.finished_at = utcnow()
            job.video.status = self._VIDEO_STATUS_FOR_SETTLED_JOB[job.status]
        return job
