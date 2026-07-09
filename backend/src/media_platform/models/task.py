from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from media_platform.db.base import Base, TimestampMixin, UuidPkMixin
from media_platform.models.enums import TaskName, TaskStatus

if TYPE_CHECKING:
    from media_platform.models.job import Job


class Task(UuidPkMixin, TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        # Idempotency anchor (ADR-0004): a redelivered execution converges on
        # the same row instead of creating a sibling.
        UniqueConstraint("job_id", "name", name="uq_tasks_job_name"),
        # Serves the Milestone 5 reconciliation sweep ("stuck since ...").
        Index("ix_tasks_status_queued_at", "status", "queued_at"),
    )

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), nullable=False, index=True)
    name: Mapped[TaskName] = mapped_column(
        Enum(TaskName, name="task_name", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, name="task_status", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=TaskStatus.PENDING,
    )
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=3)
    celery_task_id: Mapped[str | None] = mapped_column(String(155), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped[Job] = relationship(back_populates="tasks")
