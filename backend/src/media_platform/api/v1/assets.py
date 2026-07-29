from uuid import UUID

from fastapi import APIRouter

from media_platform.api.deps import CurrentUserDep, DbDep, StorageDep
from media_platform.schemas.assets import AssetDownloadResponse
from media_platform.services import access

router = APIRouter(prefix="/assets", tags=["assets"])


@router.get("/{asset_id}/download", response_model=AssetDownloadResponse)
def download_asset(
    asset_id: UUID, user: CurrentUserDep, db: DbDep, storage: StorageDep
) -> AssetDownloadResponse:
    # Ownership (and soft-deletion) is decided by services.access, not here:
    # this route used to check the owner but not deleted_at, and so kept
    # handing out presigned URLs for videos their owner had deleted.
    asset = access.owned_asset(db, owner=user, asset_id=asset_id)
    presigned = storage.presign_download(key=asset.storage_key)
    return AssetDownloadResponse(download_url=presigned.url, expires_at=presigned.expires_at)
