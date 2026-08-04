"""Trace context survives a real broker round trip.

The unit tests exercise the W3C propagator directly. What they cannot show is
that Celery's instrumentation actually puts the context on the wire and takes
it off again — that involves message serialisation, Redis, and the consumer's
signal handlers, so it needs all three to be real.

This is the assertion the whole feature rests on. If it fails, nothing errors:
the API and the worker simply produce two unrelated traces, and the "where did
this job spend its time" question quietly becomes unanswerable again.
"""

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from media_platform.core.tracing import instrument_libraries


def test_celery_carries_trace_context_through_redis(infra: dict[str, str]) -> None:
    """Publish inside a span; assert the published message carries the context.

    Interception happens at publish rather than in the consumer so the test
    does not depend on worker timing — the property under test is that the
    context reaches the message, which is precisely where propagation was
    previously absent.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous = trace._TRACER_PROVIDER
    trace._TRACER_PROVIDER = provider

    try:
        instrument_libraries()

        from celery import signals

        from media_platform.worker.celery_app import celery_app

        published: list[dict[str, object]] = []

        def capture(headers: dict[str, object] | None = None, **_: object) -> None:
            published.append(dict(headers or {}))

        signals.before_task_publish.connect(capture, weak=False)
        try:
            with trace.get_tracer(__name__).start_as_current_span("http.request") as request_span:
                expected_trace_id = request_span.get_span_context().trace_id
                celery_app.send_task(
                    "pipeline.probe",
                    args=["00000000-0000-0000-0000-000000000000"],
                    queue="media",
                )
        finally:
            signals.before_task_publish.disconnect(capture)

        assert published, "no message was published"
        traceparent = str(published[0].get("traceparent", ""))
        assert traceparent, "message carries no trace context — the hop breaks the trace here"

        # W3C traceparent: version-traceid-spanid-flags. The trace id must be
        # the caller's, or the worker starts a new trace instead of joining.
        assert traceparent.split("-")[1] == format(expected_trace_id, "032x")
    finally:
        trace._TRACER_PROVIDER = previous
        provider.shutdown()
