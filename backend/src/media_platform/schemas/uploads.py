from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class UploadCreateRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    content_type: str = Field(min_length=1, max_length=100)


class UploadCreateResponse(BaseModel):
    video_id: UUID
    upload_url: str
    expires_at: datetime
