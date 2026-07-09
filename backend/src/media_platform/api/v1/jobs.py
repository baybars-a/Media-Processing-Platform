from uuid import UUID

from fastapi import APIRouter

from media_platform.api.deps import CurrentUserDep, DbDep, JobServiceDep
from media_platform.models.video import Video
from media_platform.schemas.jobs import JobRead
from media_platform.services.exceptions import NotOwnerError

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: UUID, user: CurrentUserDep, jobs: JobServiceDep, db: DbDep) -> JobRead:
    job = jobs.get_job(job_id)
    video = db.get(Video, job.video_id)
    if video is None or video.owner_id != user.id:
        raise NotOwnerError("job belongs to another user")
    return JobRead.from_job(job)
