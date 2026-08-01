import base64
import binascii
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from media_platform.api.deps import (
    CurrentUserDep,
    DbDep,
    JobServiceDep,
    TaskQueueDep,
    UploadServiceDep,
)
from media_platform.models.asset import Asset
from media_platform.models.enums import VideoStatus
from media_platform.models.job import Job
from media_platform.models.video import Video
from media_platform.schemas.assets import AssetRead
from media_platform.schemas.jobs import JobCreatedResponse, JobRead
from media_platform.schemas.videos import VideoList, VideoRead
from media_platform.services.exceptions import InvalidCursorError
from media_platform.worker.queueing import enqueue_all

router = APIRouter(prefix="/videos", tags=["videos"])


def _encode_cursor(created_at: datetime, video_id: UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{video_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        created_at_raw, id_raw = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(created_at_raw), UUID(id_raw)
    except (ValueError, binascii.Error) as exc:
        raise InvalidCursorError("malformed pagination cursor") from exc


@router.get("", response_model=VideoList)
def list_videos(
    user: CurrentUserDep,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(description="Opaque keyset cursor.")] = None,
    status_filter: Annotated[
        VideoStatus | None,
        Query(alias="status", description="Return only videos in this state."),
    ] = None,
) -> VideoList:
    # Keyset pagination on (created_at, id) — stable under inserts, O(log n).
    query = (
        select(Video)
        .where(Video.owner_id == user.id, Video.deleted_at.is_(None))
        .order_by(Video.created_at.desc(), Video.id.desc())
        .limit(limit + 1)
    )
    if status_filter is not None:
        # Typed as the enum, so an unknown value is rejected by request
        # validation with the list of valid states rather than silently
        # returning zero rows — a filter that quietly matches nothing is
        # indistinguishable from an empty library.
        query = query.where(Video.status == status_filter)
    if cursor is not None:
        after_created, after_id = _decode_cursor(cursor)
        query = query.where(
            (Video.created_at < after_created)
            | ((Video.created_at == after_created) & (Video.id < after_id))
        )
    rows = list(db.scalars(query))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = _encode_cursor(rows[-1].created_at, rows[-1].id) if has_more and rows else None
    return VideoList(items=[VideoRead.model_validate(v) for v in rows], next_cursor=next_cursor)


@router.get("/{video_id}", response_model=VideoRead)
def get_video(video_id: UUID, user: CurrentUserDep, uploads: UploadServiceDep) -> VideoRead:
    return VideoRead.model_validate(uploads.get_owned_video(owner=user, video_id=video_id))


@router.post(
    "/{video_id}/complete",
    response_model=JobCreatedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def complete_upload(
    video_id: UUID,
    user: CurrentUserDep,
    uploads: UploadServiceDep,
    jobs: JobServiceDep,
    db: DbDep,
    queue: TaskQueueDep,
) -> JobCreatedResponse:
    video = uploads.complete(owner=user, video_id=video_id)
    job, dispatches = jobs.create_job_for_video(video)
    # Commit BEFORE enqueueing: a worker must never receive a message that
    # points at an uncommitted row (see JobService docstring).
    db.commit()
    enqueue_all(queue, dispatches)
    return JobCreatedResponse(job_id=job.id, status=job.status)


@router.post(
    "/{video_id}/jobs",
    response_model=JobCreatedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def rerun_pipeline(
    video_id: UUID,
    user: CurrentUserDep,
    uploads: UploadServiceDep,
    jobs: JobServiceDep,
    db: DbDep,
    queue: TaskQueueDep,
) -> JobCreatedResponse:
    """Re-run processing for an uploaded/ready/failed video — this is also the
    dead-letter replay path. 409 while a job is active, 429 over the cap."""
    video = uploads.get_owned_video(owner=user, video_id=video_id)
    job, dispatches = jobs.create_job_for_video(video)
    db.commit()
    enqueue_all(queue, dispatches)
    return JobCreatedResponse(job_id=job.id, status=job.status)


@router.get("/{video_id}/jobs", response_model=list[JobRead])
def list_jobs_for_video(
    video_id: UUID, user: CurrentUserDep, uploads: UploadServiceDep, db: DbDep
) -> list[JobRead]:
    video = uploads.get_owned_video(owner=user, video_id=video_id)
    # Ordered in SQL and tasks eager-loaded in one extra round trip. Reading
    # `video.jobs` and letting each JobRead touch `job.tasks` costs 1+N queries
    # — and this is the endpoint the dashboard polls every 2 seconds per open
    # video, so N grows with a video's re-run history on a hot loop.
    jobs = db.scalars(
        select(Job)
        .where(Job.video_id == video.id)
        .options(selectinload(Job.tasks))
        .order_by(Job.created_at.desc())
    ).all()
    return [JobRead.from_job(job) for job in jobs]


@router.get("/{video_id}/assets", response_model=list[AssetRead])
def list_assets_for_video(
    video_id: UUID, user: CurrentUserDep, uploads: UploadServiceDep, db: DbDep
) -> list[AssetRead]:
    video = uploads.get_owned_video(owner=user, video_id=video_id)
    rows = db.scalars(select(Asset).where(Asset.video_id == video.id).order_by(Asset.kind))
    return [AssetRead.model_validate(a) for a in rows]
