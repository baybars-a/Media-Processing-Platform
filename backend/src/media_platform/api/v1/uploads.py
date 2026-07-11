from fastapi import APIRouter, status

from media_platform.api.deps import CurrentUserDep, DbDep, UploadServiceDep
from media_platform.schemas.uploads import UploadCreateRequest, UploadCreateResponse

router = APIRouter(prefix="/uploads", tags=["uploads"])


@router.post("", response_model=UploadCreateResponse, status_code=status.HTTP_201_CREATED)
def create_upload(
    payload: UploadCreateRequest, user: CurrentUserDep, uploads: UploadServiceDep, db: DbDep
) -> UploadCreateResponse:
    video, presigned = uploads.initiate(
        owner=user,
        filename=payload.filename,
        size_bytes=payload.size_bytes,
        content_type=payload.content_type,
    )
    db.commit()  # the client may PUT and complete immediately
    return UploadCreateResponse(
        video_id=video.id, upload_url=presigned.url, expires_at=presigned.expires_at
    )
