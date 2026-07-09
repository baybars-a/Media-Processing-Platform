from uuid import UUID

from fastapi import APIRouter

from media_platform.api.deps import CurrentUserDep, DbDep, StorageDep
from media_platform.models.asset import Asset
from media_platform.models.video import Video
from media_platform.schemas.assets import AssetDownloadResponse
from media_platform.services.exceptions import NotFoundError, NotOwnerError

router = APIRouter(prefix="/assets", tags=["assets"])


@router.get("/{asset_id}/download", response_model=AssetDownloadResponse)
def download_asset(
    asset_id: UUID, user: CurrentUserDep, db: DbDep, storage: StorageDep
) -> AssetDownloadResponse:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError(f"asset {asset_id} does not exist")
    video = db.get(Video, asset.video_id)
    if video is None or video.owner_id != user.id:
        raise NotOwnerError("asset belongs to another user")
    presigned = storage.presign_download(key=asset.storage_key)
    return AssetDownloadResponse(download_url=presigned.url, expires_at=presigned.expires_at)
