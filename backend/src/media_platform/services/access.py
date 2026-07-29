"""Resource ownership: the single implementation of "may this caller touch
this row".

The rule was previously re-derived at each router — videos checked owner AND
soft-deletion, jobs and assets checked owner only. Duplicated authorization
does not drift in lockstep, it drifts into holes: asset downloads kept issuing
presigned URLs for videos the owner had already deleted.

Kept as functions over a Session rather than a service object because there is
no state to hold and every caller already has a session. The video is the root
of the ownership graph — jobs and assets are reachable only through one, so
each lookup resolves to a video and applies the same rule there.
"""

from uuid import UUID

from sqlalchemy.orm import Session, selectinload

from media_platform.models.asset import Asset
from media_platform.models.job import Job
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.services.exceptions import NotFoundError, NotOwnerError


def owned_video(session: Session, *, owner: User, video_id: UUID) -> Video:
    """A soft-deleted video is indistinguishable from a missing one: the owner
    asked for it to be gone, so 404 is the honest answer rather than 403."""
    video = session.get(Video, video_id)
    if video is None or video.deleted_at is not None:
        raise NotFoundError(f"video {video_id} does not exist")
    if video.owner_id != owner.id:
        # 403, not 404: per docs/api-design.md we do not hide the existence of
        # resources belonging to other users.
        raise NotOwnerError("video belongs to another user")
    return video


def owned_job(session: Session, *, owner: User, job_id: UUID) -> Job:
    # Tasks are eager-loaded because every caller renders them (JobRead carries
    # the per-task breakdown) and this is the job-polling endpoint. Leaving it
    # lazy adds a round trip to a request the dashboard makes every 2 seconds.
    job = session.get(Job, job_id, options=[selectinload(Job.tasks)])
    if job is None:
        raise NotFoundError(f"job {job_id} does not exist")
    owned_video(session, owner=owner, video_id=job.video_id)
    return job


def owned_asset(session: Session, *, owner: User, asset_id: UUID) -> Asset:
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"asset {asset_id} does not exist")
    owned_video(session, owner=owner, video_id=asset.video_id)
    return asset
