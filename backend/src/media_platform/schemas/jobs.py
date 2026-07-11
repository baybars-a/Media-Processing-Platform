from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from media_platform.models.enums import JobStatus, TaskName, TaskStatus
from media_platform.models.job import Job


class TaskRead(BaseModel):
    name: TaskName
    status: TaskStatus
    attempts: int
    error: str | None
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class JobProgress(BaseModel):
    total_tasks: int
    succeeded: int
    failed: int


class JobRead(BaseModel):
    id: UUID
    video_id: UUID
    status: JobStatus
    progress: JobProgress
    tasks: list[TaskRead]
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def from_job(cls, job: Job) -> "JobRead":
        statuses = [t.status for t in job.tasks]
        return cls(
            id=job.id,
            video_id=job.video_id,
            status=job.status,
            progress=JobProgress(
                total_tasks=len(statuses),
                succeeded=statuses.count(TaskStatus.SUCCEEDED),
                failed=statuses.count(TaskStatus.FAILED),
            ),
            tasks=[
                TaskRead.model_validate(t) for t in sorted(job.tasks, key=lambda t: t.name.value)
            ],
            created_at=job.created_at,
            finished_at=job.finished_at,
        )


class JobCreatedResponse(BaseModel):
    job_id: UUID
    status: JobStatus


class DeadLetterRead(BaseModel):
    job_id: UUID
    video_id: UUID
    task_name: TaskName
    attempts: int
    error: str | None
    failed_at: datetime | None
