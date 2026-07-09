"""ORM models. Importing this package registers every table on Base.metadata,
which Alembic's env.py relies on for autogenerate comparisons."""

from media_platform.models.asset import Asset
from media_platform.models.enums import AssetKind, JobStatus, TaskName, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.user import User
from media_platform.models.video import Video

__all__ = [
    "Asset",
    "AssetKind",
    "Job",
    "JobStatus",
    "Task",
    "TaskName",
    "TaskStatus",
    "User",
    "Video",
    "VideoStatus",
]
