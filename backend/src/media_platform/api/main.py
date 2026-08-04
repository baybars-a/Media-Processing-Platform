import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from media_platform.api import health, metrics, v1
from media_platform.api.errors import register_error_handlers
from media_platform.core.config import get_settings
from media_platform.core.logging import configure_logging, get_logger
from media_platform.core.tracing import configure_tracing, instrument_fastapi, shutdown_tracing
from media_platform.schemas.common import ERROR_RESPONSES
from media_platform.storage.object_storage import get_object_storage

logger = get_logger(__name__)


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(json_output=settings.log_json, level=logging.INFO)
    # Before any database work: SQLAlchemy instrumentation patches engine
    # creation, so an engine built first would never be traced. The engine is
    # lazy, and nothing below touches it.
    configure_tracing(service_name=f"{settings.app_name}-api")
    if settings.object_storage_create_bucket:
        get_object_storage().ensure_bucket()
    logger.info("api_started", environment=settings.environment)
    try:
        yield
    finally:
        # Flush whatever is still batched; an unflushed queue loses exactly the
        # spans from the shutdown being investigated.
        shutdown_tracing()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Media Processing Platform",
        version="0.2.0",
        lifespan=_lifespan,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id", str(uuid.uuid4()))
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers["x-request-id"] = request_id
        logger.info(
            "request",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            request_id=request_id,
        )
        return response

    app.middleware("http")(metrics.http_metrics_middleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_settings().cors_allow_origins,
        allow_credentials=False,  # bearer tokens, not cookies
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # After the middleware stack so server spans wrap it, and before routers so
    # every route is covered.
    instrument_fastapi(app)

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(metrics.router)
    # Every v1 route documents the error envelope it actually returns; without
    # this the generated spec promises FastAPI's default `{"detail": ...}`.
    app.include_router(v1.router, responses=ERROR_RESPONSES)
    return app


app = create_app()
