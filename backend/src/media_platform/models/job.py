from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, SmallInteger
from sqlalchemy.orm import Mapped, mapped_column, relationship

from media_platform.db.base import Base, TimestampMixin, UuidPkMixin
from media_platform.models.enums import JobStatus

if TYPE_CHECKING:
    from media_platform.models.task import Task
    from media_platform.models.video import Video


class Job(UuidPkMixin, TimestampMixin, Base):
    __tablename__ = "jobs"

    video_id: Mapped[UUID] = mapped_column(ForeignKey("videos.id"), nullable=False, index=True)
    pipeline_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    # Denormalized from task states — updated in the same transaction as any
    # task transition, never independently (ADR-0004).
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="job_status", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=JobStatus.QUEUED,
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    video: Mapped[Video] = relationship(back_populates="jobs")
    tasks: Mapped[list[Task]] = relationship(back_populates="job", cascade="all, delete-orphan")
