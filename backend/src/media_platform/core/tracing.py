"""Distributed tracing (OpenTelemetry).

The question this exists to answer is "a job took 90 seconds — where did the
time go?", and in this system that question crosses a process boundary. A user
uploads through the API, the API commits and publishes to Redis, and some
worker picks the message up seconds or minutes later, on another host. Metrics
say *which stage* is slow in aggregate; logs say what happened inside one
process. Neither can tell you that THIS job waited 40s in a queue and then
spent 50s in ffmpeg. Only a trace that survives the queue hop can.

Three decisions worth stating:

1. **Opt-in by endpoint.** With OTEL_EXPORTER_OTLP_ENDPOINT unset, no SDK is
   installed and `get_tracer` returns the API's no-op tracer: manual spans
   compile to almost nothing, and tests and CI need no collector. Tracing is an
   environment's decision, not the code's.

2. **The exporter must never be able to block the app.** BatchSpanProcessor
   hands spans to a background thread; if the collector is down, spans are
   dropped, not queued into the request path. A telemetry outage must not
   become a service outage — the same rule as every other outbound call here.

3. **Sampling defaults to everything, deliberately.** The usual argument for
   sampling is request volume, but the interesting unit here is a *job*, and
   jobs are comparatively rare and expensive. Sampling one in a hundred would
   mostly discard the slow outliers the trace exists to explain. The ratio is
   configurable for when volume changes that calculus; parent-based, so a
   sampling decision made at the API is honoured by the worker rather than
   re-rolled halfway through a trace.
"""

from __future__ import annotations

import atexit
from typing import TYPE_CHECKING, Any

import structlog

# Only the API package is imported eagerly. It is small and dependency-free by
# design, and it is all `get_tracer` and `add_trace_context` need — the SDK
# (exporters, batch processors, samplers, gRPC) is pulled in by
# `configure_tracing` and only when an endpoint is actually configured. A
# process with tracing disabled therefore never loads it: the unit suite went
# from 1.6s to 6.1s when these were module-level, which is the same cost every
# short-lived process would have paid at startup for nothing.
from opentelemetry import trace
from opentelemetry.trace import Span, Tracer

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider

logger = get_logger(__name__)

_configured = False
_provider: TracerProvider | None = None


def get_tracer(name: str) -> Tracer:
    """A tracer that is safe to call whether or not tracing is configured.

    Unconfigured, this is the OTel API's no-op implementation, so instrumented
    code paths carry no runtime cost and no import-order requirement.
    """
    return trace.get_tracer(name)


def configure_tracing(*, service_name: str) -> None:
    """Install the SDK and auto-instrumentation for this process. Idempotent.

    MUST run before the first database engine is built: SQLAlchemy
    instrumentation works by patching engine creation, so an engine that
    already exists is never traced. Both entry points (API lifespan, Celery
    worker init) satisfy this because the engine is created lazily on first
    use.
    """
    global _configured, _provider
    if _configured:
        return
    _configured = True

    settings = get_settings()
    endpoint = settings.otel_exporter_otlp_endpoint
    if not endpoint:
        logger.debug("tracing_disabled_no_endpoint")
        return

    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    _provider = TracerProvider(
        resource=Resource.create(
            {
                # Distinguishes api from worker-media from beat in the trace UI.
                # Without it every span claims to come from one service and the
                # queue hop becomes invisible — the exact thing being traced.
                "service.name": service_name,
                "service.version": settings.app_version,
                "deployment.environment": settings.environment,
            }
        ),
        sampler=ParentBased(TraceIdRatioBased(settings.otel_traces_sampler_ratio)),
    )

    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

    _provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint, insecure=endpoint.startswith("http://"))
        )
    )
    trace.set_tracer_provider(_provider)
    instrument_libraries()

    # Spans sitting in the batch queue at exit would otherwise be lost, which
    # is worst precisely for the short-lived processes (migrate Job, one-shot
    # tasks) whose traces are hardest to reproduce.
    atexit.register(shutdown_tracing)
    logger.info(
        "tracing_configured",
        service=service_name,
        endpoint=endpoint,
        sample_ratio=settings.otel_traces_sampler_ratio,
    )


def instrument_libraries() -> None:
    """Auto-instrumentation for the boundaries we cross.

    Celery is the important one: it injects the trace context into the message
    headers on publish and extracts it on consume, which is what makes an API
    request and the worker task it triggered one trace rather than two.
    """
    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    for instrumentor in (CeleryInstrumentor(), RedisInstrumentor(), SQLAlchemyInstrumentor()):
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument()


def instrument_fastapi(app: Any) -> None:
    """Server spans for HTTP. API-only, so the worker image never imports it.

    Health and metrics endpoints are excluded: they are scraped every few
    seconds by machines, and tracing them buries real user traffic in noise
    while multiplying export volume for no diagnostic value.
    """
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")


def shutdown_tracing() -> None:
    """Flush pending spans. Safe to call when tracing was never configured."""
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None


def reset_tracing_after_fork() -> None:
    """Forget the inherited provider so a forked child builds its own.

    A prefork child inherits the parent's TracerProvider but NOT the
    BatchSpanProcessor's export thread — threads do not survive fork. Without
    this the child holds a provider that accepts spans and never exports them,
    which is worse than no tracing because it looks configured.

    The inherited provider is dropped rather than shut down: shutting it down
    would try to flush through an exporter whose thread no longer exists.
    Exactly parallel to dispose_engine() for the inherited connection pool.
    """
    global _configured, _provider
    _configured = False
    _provider = None


def add_trace_context(
    _logger: structlog.types.WrappedLogger,
    _method: str,
    event: structlog.types.EventDict,
) -> structlog.types.EventDict:
    """structlog processor stamping trace_id/span_id onto every log line.

    This is the join between the two telemetry systems, and it is what makes
    the pair useful rather than merely present: an error log names its trace,
    so "this job failed" leads directly to the waterfall showing what it was
    doing at the time. Formatted as 32/16 lowercase hex — the W3C
    representation every trace UI accepts as a search key.
    """
    span = trace.get_current_span()
    context = span.get_span_context()
    if context.is_valid:
        event["trace_id"] = format(context.trace_id, "032x")
        event["span_id"] = format(context.span_id, "016x")
    return event


def record_exception(span: Span, exc: BaseException) -> None:
    """Mark a span failed and attach the exception.

    Kept here so every call site records failures the same way; a span that
    ends without its error looks like a success in the UI.
    """
    span.record_exception(exc)
    span.set_status(trace.Status(trace.StatusCode.ERROR, str(exc)))
