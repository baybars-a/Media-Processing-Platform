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

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from media_platform.db.base import utcnow
from media_platform.models.enums import JobStatus, TaskName, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.services import pipeline
from media_platform.services.exceptions import InvalidStateError, NotFoundError
from media_platform.services.pipeline import TaskDispatch
from media_platform.services.state_machine import (
    derive_job_status,
    job_is_settled,
    transition_task,
)


@dataclass
class JobService:
    session: Session

    def create_job_for_video(self, video: Video) -> tuple[Job, list[TaskDispatch]]:
        if video.status is not VideoStatus.UPLOADED:
            raise InvalidStateError(
                f"video must be 'uploaded' to start processing, is '{video.status.value}'"
            )
        active = self.session.scalars(
            select(Job).where(
                Job.video_id == video.id,
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        ).first()
        if active is not None:
            raise InvalidStateError(f"job {active.id} is already active for this video")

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

    # -- worker-side transitions ------------------------------------------------

    def start_task(self, task_row_id: UUID) -> Task | None:
        """QUEUED -> RUNNING. Returns None when the row does not exist (message
        for a transaction that never committed): ack and drop, don't crash."""
        locked = self._locked_task_and_job(task_row_id)
        if locked is None:
            return None
        task, job = locked
        transition_task(task, TaskStatus.RUNNING)
        task.attempts += 1
        self._refresh_job(job)
        return task

    def complete_task(self, task_row_id: UUID) -> list[TaskDispatch]:
        """RUNNING -> SUCCEEDED, then queue whatever the success unblocked."""
        task, job = self._require_locked(task_row_id)
        transition_task(task, TaskStatus.SUCCEEDED)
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

    def _refresh_job(self, job: Job) -> Job:
        """Recompute derived job (and video) status in the same transaction as
        the task transition that triggered it (ADR-0004). Caller must hold the
        job row lock (_locked_task_and_job) except during initial job creation."""
        statuses = [t.status for t in job.tasks]
        job.status = derive_job_status(statuses)
        if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
            if job_is_settled(statuses) and job.finished_at is None:
                job.finished_at = utcnow()
            video = job.video
            video.status = (
                VideoStatus.READY if job.status is JobStatus.SUCCEEDED else VideoStatus.FAILED
            )
        return job
