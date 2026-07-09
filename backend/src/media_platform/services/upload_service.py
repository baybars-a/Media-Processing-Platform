"""Upload brokering per ADR-0003: the API validates metadata and hands out
presigned URLs; bytes go straight to object storage."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from media_platform.core.config import Settings
from media_platform.models.enums import VideoStatus
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.services.exceptions import (
    InvalidStateError,
    NotFoundError,
    NotOwnerError,
    UploadValidationError,
)
from media_platform.storage import keys
from media_platform.storage.object_storage import ObjectStorage, PresignedUpload


@dataclass
class UploadService:
    session: Session
    storage: ObjectStorage
    settings: Settings

    def initiate(
        self, *, owner: User, filename: str, size_bytes: int, content_type: str
    ) -> tuple[Video, PresignedUpload]:
        if content_type not in self.settings.allowed_content_types:
            raise UploadValidationError(f"content type '{content_type}' is not allowed")
        if size_bytes <= 0 or size_bytes > self.settings.max_upload_bytes:
            raise UploadValidationError(
                f"size must be between 1 and {self.settings.max_upload_bytes} bytes"
            )

        video_id = uuid4()  # generated here so the storage key can embed it pre-commit
        video = Video(
            id=video_id,
            owner_id=owner.id,
            original_filename=filename,
            storage_key=keys.raw_video_key(video_id, content_type),
            size_bytes=size_bytes,
            content_type=content_type,
        )
        self.session.add(video)
        self.session.flush()
        presigned = self.storage.presign_upload(key=video.storage_key, content_type=content_type)
        return video, presigned

    def complete(self, *, owner: User, video_id: UUID) -> Video:
        """Verify the client's claim server-side before trusting it (ADR-0003):
        the object must exist and match the declared size exactly."""
        video = self.get_owned_video(owner=owner, video_id=video_id)
        if video.status is not VideoStatus.PENDING_UPLOAD:
            raise InvalidStateError(f"upload already completed (status '{video.status.value}')")

        stat = self.storage.head(video.storage_key)
        if stat is None:
            raise UploadValidationError("no object found in storage; upload before completing")
        if stat.size_bytes != video.size_bytes:
            raise UploadValidationError(
                f"uploaded size {stat.size_bytes} does not match declared {video.size_bytes}"
            )

        video.status = VideoStatus.UPLOADED
        return video

    def get_owned_video(self, *, owner: User, video_id: UUID) -> Video:
        video = self.session.get(Video, video_id)
        if video is None or video.deleted_at is not None:
            raise NotFoundError(f"video {video_id} does not exist")
        if video.owner_id != owner.id:
            raise NotOwnerError("video belongs to another user")
        return video
