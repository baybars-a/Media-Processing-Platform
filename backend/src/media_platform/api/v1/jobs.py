from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import select

from media_platform.api.deps import CurrentUserDep, DbDep, JobServiceDep
from media_platform.models.enums import TaskStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.schemas.jobs import DeadLetterRead, JobRead
from media_platform.services import access

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/dead-letters", response_model=list[DeadLetterRead])
def list_dead_letters(
    user: CurrentUserDep,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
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
def get_job(job_id: UUID, user: CurrentUserDep, db: DbDep) -> JobRead:
    return JobRead.from_job(access.owned_job(db, owner=user, job_id=job_id))


@router.post("/{job_id}/cancel", response_model=JobRead)
def cancel_job(job_id: UUID, user: CurrentUserDep, jobs: JobServiceDep, db: DbDep) -> JobRead:
    access.owned_job(db, owner=user, job_id=job_id)
    # cancel_job re-reads the row under FOR UPDATE; the check above is an
    # authorization gate, not the read the mutation is built on.
    cancelled = JobRead.from_job(jobs.cancel_job(job_id))
    db.commit()
    return cancelled
