from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from media_platform.db.base import Base, TimestampMixin, UuidPkMixin
from media_platform.models.enums import VideoStatus

if TYPE_CHECKING:
    from media_platform.models.job import Job


class Video(UuidPkMixin, TimestampMixin, Base):
    __tablename__ = "videos"
    __table_args__ = (
        Index(
            "ix_videos_owner_created",
            "owner_id",
            "created_at",
            postgresql_where="deleted_at IS NULL",
        ),
    )

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    # NUMERIC(10,3) in the database — exact, no binary-float drift on a value
    # that is compared and displayed. asdecimal=False makes the Python side
    # match the annotation: without it the driver hands back Decimal while
    # mypy proves `float`, so every arithmetic use site is an unchecked
    # Decimal/float TypeError waiting for its first caller. The column type is
    # unchanged, so no migration is required.
    duration_seconds: Mapped[float | None] = mapped_column(
        Numeric(10, 3, asdecimal=False), nullable=True
    )
    status: Mapped[VideoStatus] = mapped_column(
        Enum(VideoStatus, name="video_status", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=VideoStatus.PENDING_UPLOAD,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    jobs: Mapped[list[Job]] = relationship(back_populates="video")
