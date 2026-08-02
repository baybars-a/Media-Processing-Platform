import pytest
from sqlalchemy.orm import Session

from media_platform.core.config import Settings
from media_platform.models.enums import VideoStatus
from media_platform.models.user import User
from media_platform.services.exceptions import (
    InvalidStateError,
    NotOwnerError,
    UploadValidationError,
)
from media_platform.services.upload_service import UploadService
from media_platform.storage.object_storage import ObjectStat
from tests.conftest import FakeStorage


def make_settings() -> Settings:
    return Settings(jwt_secret="unit-test-secret-0123456789abcdef012345", _env_file=None)


def make_service(session: Session, storage: FakeStorage) -> UploadService:
    return UploadService(session=session, storage=storage.as_storage(), settings=make_settings())


class TestInitiate:
    def test_happy_path_generates_server_side_key(self, session: Session, user: User) -> None:
        svc = make_service(session, FakeStorage())
        video, presigned = svc.initiate(
            owner=user, filename="../../etc/passwd.mp4", size_bytes=1024, content_type="video/mp4"
        )
        # Client filename is metadata only — never part of the key.
        assert video.storage_key == f"raw/{video.id}/original.mp4"
        assert presigned.url.endswith(video.storage_key)
        assert video.status is VideoStatus.PENDING_UPLOAD

    def test_rejects_disallowed_content_type(self, session: Session, user: User) -> None:
        svc = make_service(session, FakeStorage())
        with pytest.raises(UploadValidationError):
            svc.initiate(
                owner=user, filename="x.exe", size_bytes=10, content_type="application/x-msdownload"
            )

    def test_rejects_oversize(self, session: Session, user: User) -> None:
        svc = make_service(session, FakeStorage())
        with pytest.raises(UploadValidationError):
            svc.initiate(
                owner=user,
                filename="big.mp4",
                size_bytes=make_settings().max_upload_bytes + 1,
                content_type="video/mp4",
            )


class TestComplete:
    def _initiated(self, session: Session, user: User, storage: FakeStorage):
        svc = make_service(session, storage)
        video, _ = svc.initiate(
            owner=user, filename="demo.mp4", size_bytes=1024, content_type="video/mp4"
        )
        return svc, video

    def test_happy_path(self, session: Session, user: User) -> None:
        storage = FakeStorage(stat=ObjectStat(size_bytes=1024, content_type="video/mp4"))
        svc, video = self._initiated(session, user, storage)
        assert svc.complete(owner=user, video_id=video.id).status is VideoStatus.UPLOADED

    def test_missing_object_rejected(self, session: Session, user: User) -> None:
        svc, video = self._initiated(session, user, FakeStorage(stat=None))
        with pytest.raises(UploadValidationError, match="no object found"):
            svc.complete(owner=user, video_id=video.id)

    def test_size_mismatch_rejected_and_bytes_reclaimed(self, session: Session, user: User) -> None:
        """A presigned PUT is not signed over content length, so the declared
        size is a claim a client can break to park bytes we never asked for.
        Rejecting the completion is not enough — the object must go back, or
        the bucket is a free unbounded store for any authenticated user."""
        storage = FakeStorage(stat=ObjectStat(size_bytes=50 * 1024**3, content_type="video/mp4"))
        svc, video = self._initiated(session, user, storage)

        with pytest.raises(UploadValidationError, match="does not match"):
            svc.complete(owner=user, video_id=video.id)

        assert storage.deleted == [video.storage_key]
        # Still claimable: the client may re-upload the correct object.
        assert video.status is VideoStatus.PENDING_UPLOAD

    def test_reclamation_failure_does_not_mask_the_validation_error(
        self, session: Session, user: User
    ) -> None:
        """Storage trouble must not replace the client's actionable 422 with a
        500. The abandoned object is swept later by expire_stale_uploads."""
        storage = FakeStorage(
            stat=ObjectStat(size_bytes=999, content_type="video/mp4"),
            delete_error=OSError("storage unavailable"),
        )
        svc, video = self._initiated(session, user, storage)

        with pytest.raises(UploadValidationError, match="does not match"):
            svc.complete(owner=user, video_id=video.id)

    def test_missing_object_deletes_nothing(self, session: Session, user: User) -> None:
        """Nothing was stored, so there is nothing to reclaim."""
        storage = FakeStorage(stat=None)
        svc, video = self._initiated(session, user, storage)
        with pytest.raises(UploadValidationError):
            svc.complete(owner=user, video_id=video.id)
        assert storage.deleted == []

    def test_double_complete_rejected(self, session: Session, user: User) -> None:
        storage = FakeStorage(stat=ObjectStat(size_bytes=1024, content_type="video/mp4"))
        svc, video = self._initiated(session, user, storage)
        svc.complete(owner=user, video_id=video.id)
        with pytest.raises(InvalidStateError):
            svc.complete(owner=user, video_id=video.id)

    def test_foreign_video_forbidden(self, session: Session, user: User) -> None:
        storage = FakeStorage(stat=ObjectStat(size_bytes=1024, content_type="video/mp4"))
        svc, video = self._initiated(session, user, storage)
        intruder = User(email="intruder@example.com", password_hash="x")
        session.add(intruder)
        session.flush()
        with pytest.raises(NotOwnerError):
            svc.complete(owner=intruder, video_id=video.id)
