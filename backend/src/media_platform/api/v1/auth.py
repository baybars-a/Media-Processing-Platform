from fastapi import APIRouter, Depends, status

from media_platform.api.deps import (
    AuthServiceDep,
    CurrentUserDep,
    DbDep,
    SettingsDep,
    access_token_ttl,
)
from media_platform.core import security
from media_platform.core.rate_limit import auth_rule, rate_limit
from media_platform.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserRead

# Applied to register and login only. These are the sole routes that are both
# unauthenticated and expensive (Argon2id is intentionally CPU-costly), which
# makes them a cheap way for anyone to burn the API's CPU and an unmetered
# target for credential stuffing. /me is authenticated and trivial, so it is
# governed by the token instead.
_auth_rate_limit = Depends(rate_limit("auth", auth_rule))

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_auth_rate_limit],
)
def register(payload: RegisterRequest, auth: AuthServiceDep, db: DbDep) -> UserRead:
    user = auth.register(email=payload.email, password=payload.password)
    db.commit()  # before the response: the client may log in immediately
    return UserRead(id=user.id, email=user.email, created_at=user.created_at)


@router.post("/login", response_model=TokenResponse, dependencies=[_auth_rate_limit])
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
