from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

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
from media_platform.storage.object_storage import ObjectStat, ObjectStorage, PresignedUpload


@dataclass
class FakeStorage:
    """Stands in for ObjectStorage: same duck type, no network."""

    stat: ObjectStat | None = None

    def presign_upload(self, *, key: str, content_type: str) -> PresignedUpload:
        return PresignedUpload(url=f"https://fake/{key}", expires_at=datetime.now(UTC))

    def head(self, key: str) -> ObjectStat | None:
        return self.stat


def make_settings() -> Settings:
    return Settings(jwt_secret="unit-test-secret-0123456789abcdef012345", _env_file=None)


def make_service(session: Session, storage: FakeStorage) -> UploadService:
    return UploadService(
        session=session, storage=cast(ObjectStorage, storage), settings=make_settings()
    )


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

    def test_size_mismatch_rejected(self, session: Session, user: User) -> None:
        storage = FakeStorage(stat=ObjectStat(size_bytes=999, content_type="video/mp4"))
        svc, video = self._initiated(session, user, storage)
        with pytest.raises(UploadValidationError, match="does not match"):
            svc.complete(owner=user, video_id=video.id)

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
