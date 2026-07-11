"""FastAPI dependency wiring: the composition root where infrastructure meets
the service layer. Routers depend on these, never on globals."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from media_platform.core import security
from media_platform.core.config import Settings, get_settings
from media_platform.db.session import get_session_factory
from media_platform.models.user import User
from media_platform.services.auth_service import AuthService
from media_platform.services.exceptions import InvalidCredentialsError
from media_platform.services.job_service import JobService
from media_platform.services.upload_service import UploadService
from media_platform.storage.object_storage import ObjectStorage, get_object_storage
from media_platform.worker.celery_app import celery_app
from media_platform.worker.queueing import CeleryTaskQueue

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_db() -> Iterator[Session]:
    """Session per request. Mutating routes COMMIT EXPLICITLY before
    returning — never here. Yield-dependency teardown runs after the response
    has been sent, so committing here lets a fast client observe the response
    and issue a follow-up request before the data is committed (a
    read-your-writes race we hit live: register 201, then login 401).
    Teardown only rolls back whatever a route failed to commit."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


DbDep = Annotated[Session, Depends(get_db)]


StorageDep = Annotated[ObjectStorage, Depends(get_object_storage)]


def get_task_queue() -> CeleryTaskQueue:
    return CeleryTaskQueue(celery_app)


TaskQueueDep = Annotated[CeleryTaskQueue, Depends(get_task_queue)]

_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    db: DbDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise InvalidCredentialsError("missing bearer token")
    try:
        user_id = security.decode_access_token(
            credentials.credentials,
            secret=settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except security.InvalidTokenError as exc:
        raise InvalidCredentialsError("invalid or expired token") from exc
    user = db.get(User, user_id)
    if user is None:
        raise InvalidCredentialsError("user no longer exists")
    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


def get_auth_service(db: DbDep) -> AuthService:
    return AuthService(db)


def get_upload_service(db: DbDep, storage: StorageDep, settings: SettingsDep) -> UploadService:
    return UploadService(session=db, storage=storage, settings=settings)


def get_job_service(db: DbDep) -> JobService:
    return JobService(db)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
UploadServiceDep = Annotated[UploadService, Depends(get_upload_service)]
JobServiceDep = Annotated[JobService, Depends(get_job_service)]


def access_token_ttl(settings: Settings) -> timedelta:
    return timedelta(minutes=settings.access_token_ttl_minutes)
