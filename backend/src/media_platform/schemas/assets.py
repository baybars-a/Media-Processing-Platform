from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from media_platform.models.enums import AssetKind


class AssetRead(BaseModel):
    id: UUID
    kind: AssetKind
    size_bytes: int
    meta: dict[str, Any] = Field(serialization_alias="metadata")
    created_at: datetime

    model_config = {"from_attributes": True}


class AssetDownloadResponse(BaseModel):
    download_url: str
    expires_at: datetime
