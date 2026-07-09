from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from media_platform.models.enums import VideoStatus


class VideoRead(BaseModel):
    id: UUID
    original_filename: str
    size_bytes: int
    content_type: str
    duration_seconds: float | None
    status: VideoStatus
    created_at: datetime

    model_config = {"from_attributes": True}


class VideoList(BaseModel):
    items: list[VideoRead]
    next_cursor: str | None
