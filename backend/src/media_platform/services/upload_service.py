"""Upload brokering per ADR-0003: the API validates metadata and hands out
presigned URLs; bytes go straight to object storage."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from media_platform.core.config import Settings
from media_platform.core.logging import get_logger
from media_platform.models.enums import VideoStatus
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.services import access
from media_platform.services.exceptions import (
    InvalidStateError,
    UploadValidationError,
)
from media_platform.storage import keys
from media_platform.storage.object_storage import ObjectStorage, PresignedUpload

logger = get_logger(__name__)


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
            # A presigned PUT is signed over the key and content type, not the
            # length, so the declared size is a claim the client can break —
            # deliberately, to park bytes we would otherwise store forever.
            # Rejecting is not enough; the bytes have to go back. The video
            # stays pending_upload so the client may re-upload correctly.
            self._discard_object(video, reason="size_mismatch")
            raise UploadValidationError(
                f"uploaded size {stat.size_bytes} does not match declared {video.size_bytes}"
            )

        video.status = VideoStatus.UPLOADED
        return video

    def _discard_object(self, video: Video, *, reason: str) -> None:
        """Best-effort reclamation of bytes we have decided not to keep.

        Failure here must not mask the validation error the caller is about to
        raise — that error is the client's actionable information. Anything we
        fail to delete stays pending_upload and is swept later by
        MaintenanceService.expire_stale_uploads, so nothing leaks permanently.
        """
        try:
            self.storage.delete(video.storage_key)
        except Exception:
            logger.warning(
                "discard_object_failed",
                video_id=str(video.id),
                storage_key=video.storage_key,
                reason=reason,
                exc_info=True,
            )
            return
        logger.info("discarded_object", video_id=str(video.id), reason=reason)

    def get_owned_video(self, *, owner: User, video_id: UUID) -> Video:
        """Delegates to the one implementation of the ownership rule."""
        return access.owned_video(self.session, owner=owner, video_id=video_id)
