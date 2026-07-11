from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import select

from media_platform.api.deps import CurrentUserDep, DbDep, JobServiceDep
from media_platform.models.enums import TaskStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.schemas.jobs import DeadLetterRead, JobRead
from media_platform.services.exceptions import NotOwnerError

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _owned_job(job_id: UUID, user_id: UUID, jobs: JobServiceDep, db: DbDep) -> Job:
    job = jobs.get_job(job_id)
    video = db.get(Video, job.video_id)
    if video is None or video.owner_id != user_id:
        raise NotOwnerError("job belongs to another user")
    return job


@router.get("/dead-letters", response_model=list[DeadLetterRead])
def list_dead_letters(
    user: CurrentUserDep,
    db: DbDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[DeadLetterRead]:
    """The dead-letter view: permanently failed tasks across the caller's
    jobs. The tasks table is the DLQ (see docs/queue-design.md); replay is
    POST /v1/videos/{id}/jobs once the underlying cause is addressed."""
    rows = db.execute(
        select(Task, Job.video_id)
        .join(Job, Task.job_id == Job.id)
        .join(Video, Job.video_id == Video.id)
        .where(Video.owner_id == user.id, Task.status == TaskStatus.FAILED)
        .order_by(Task.finished_at.desc())
        .limit(limit)
    ).all()
    return [
        DeadLetterRead(
            job_id=task.job_id,
            video_id=video_id,
            task_name=task.name,
            attempts=task.attempts,
            error=task.error,
            failed_at=task.finished_at,
        )
        for task, video_id in rows
    ]


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: UUID, user: CurrentUserDep, jobs: JobServiceDep, db: DbDep) -> JobRead:
    return JobRead.from_job(_owned_job(job_id, user.id, jobs, db))


@router.post("/{job_id}/cancel", response_model=JobRead)
def cancel_job(job_id: UUID, user: CurrentUserDep, jobs: JobServiceDep, db: DbDep) -> JobRead:
    _owned_job(job_id, user.id, jobs, db)
    cancelled = JobRead.from_job(jobs.cancel_job(job_id))
    db.commit()
    return cancelled
