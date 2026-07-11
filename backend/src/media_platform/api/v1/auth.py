from fastapi import APIRouter, status

from media_platform.api.deps import (
    AuthServiceDep,
    CurrentUserDep,
    DbDep,
    SettingsDep,
    access_token_ttl,
)
from media_platform.core import security
from media_platform.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserRead

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, auth: AuthServiceDep, db: DbDep) -> UserRead:
    user = auth.register(email=payload.email, password=payload.password)
    db.commit()  # before the response: the client may log in immediately
    return UserRead(id=user.id, email=user.email, created_at=user.created_at)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, auth: AuthServiceDep, settings: SettingsDep) -> TokenResponse:
    user = auth.authenticate(email=payload.email, password=payload.password)
    token = security.create_access_token(
        user_id=user.id,
        secret=settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
        ttl=access_token_ttl(settings),
    )
    return TokenResponse(access_token=token)


@router.get("/me", response_model=UserRead)
def me(user: CurrentUserDep) -> UserRead:
    return UserRead(id=user.id, email=user.email, created_at=user.created_at)
