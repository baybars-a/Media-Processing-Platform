"""Maps domain exceptions to the HTTP error envelope. Services raise domain
errors; only this module knows which status code each one deserves."""

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from media_platform.core.logging import get_logger
from media_platform.schemas.common import ErrorDetail, ErrorResponse
from media_platform.services.exceptions import (
    DomainError,
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    InvalidCursorError,
    InvalidStateError,
    NotFoundError,
    NotOwnerError,
    RateLimitedError,
    TooManyActiveJobsError,
    UploadValidationError,
)

logger = get_logger(__name__)

_STATUS_FOR_ERROR: list[tuple[type[DomainError], int]] = [
    # Order matters: subclasses before base classes.
    (EmailAlreadyRegisteredError, status.HTTP_409_CONFLICT),
    (InvalidCredentialsError, status.HTTP_401_UNAUTHORIZED),
    (NotFoundError, status.HTTP_404_NOT_FOUND),
    (NotOwnerError, status.HTTP_403_FORBIDDEN),
    (UploadValidationError, status.HTTP_422_UNPROCESSABLE_CONTENT),
    (InvalidCursorError, status.HTTP_422_UNPROCESSABLE_CONTENT),
    (TooManyActiveJobsError, status.HTTP_429_TOO_MANY_REQUESTS),
    (RateLimitedError, status.HTTP_429_TOO_MANY_REQUESTS),
    (InvalidStateError, status.HTTP_409_CONFLICT),
]


def _envelope(
    status_code: int, code: str, message: str, *, headers: dict[str, str] | None = None
) -> JSONResponse:
    """Built from the published model, not a hand-rolled dict, so the response
    body and the OpenAPI schema cannot drift apart."""
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(status_code=status_code, content=body.model_dump(), headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        for error_type, status_code in _STATUS_FOR_ERROR:
            if isinstance(exc, error_type):
                # RFC 9110: a 429 SHOULD say when to come back. Without it,
                # well-behaved clients can only guess, and usually guess "now".
                headers = (
                    {"Retry-After": str(exc.retry_after_seconds)}
                    if isinstance(exc, RateLimitedError)
                    else None
                )
                return _envelope(status_code, exc.code, exc.message, headers=headers)
        logger.error("unmapped_domain_error", error_type=type(exc).__name__)
        return _envelope(status.HTTP_500_INTERNAL_SERVER_ERROR, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", []))
        return _envelope(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "validation_error",
            f"{loc}: {first.get('msg', 'invalid request')}",
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _envelope(exc.status_code, "http_error", str(exc.detail))
