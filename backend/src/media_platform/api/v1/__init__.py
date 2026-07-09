from fastapi import APIRouter

from media_platform.api.v1 import assets, auth, jobs, uploads, videos

router = APIRouter(prefix="/v1")
router.include_router(auth.router)
router.include_router(uploads.router)
router.include_router(videos.router)
router.include_router(jobs.router)
router.include_router(assets.router)
