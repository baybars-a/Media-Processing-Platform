"""Tracing setup, and the two properties that make it worth having.

The valuable assertions here are not "a span was created" — they are that a
trace SURVIVES THE QUEUE HOP (otherwise the API and the worker produce two
unrelated traces and the whole exercise is pointless), and that logs carry the
trace id (otherwise finding the trace for a known failure means guessing).

Spans are captured with an in-memory exporter, so these run with no collector
and no network.
"""

from collections.abc import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from media_platform.core import tracing
from media_platform.core.config import Settings
from media_platform.core.tracing import add_trace_context, get_tracer, record_exception


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """A real SDK provider writing to memory, installed for one test."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    # Save the RAW global, not get_tracer_provider(): when none is set that
    # returns a ProxyTracerProvider which resolves through this same global, so
    # restoring it makes the global point at a proxy pointing at itself — an
    # infinite recursion that surfaces in whichever unrelated test imports a
    # module-level tracer next. The SDK offers no public reset, so the global
    # is manipulated directly and put back exactly as found.
    previous = trace._TRACER_PROVIDER
    trace._TRACER_PROVIDER = provider
    try:
        yield exporter
    finally:
        trace._TRACER_PROVIDER = previous
        provider.shutdown()


class TestDisabledByDefault:
    def test_no_endpoint_means_no_sdk(self, settings_override: pytest.MonkeyPatch) -> None:
        """Tracing is an environment's decision. With no endpoint configured
        the SDK is never installed, so tests, CI and any operator who has not
        deployed a collector pay nothing and need nothing."""
        settings_override.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
        assert Settings(jwt_secret="x" * 32, _env_file=None).otel_exporter_otlp_endpoint is None

    def test_tracer_is_usable_without_configuration(self) -> None:
        """Instrumented code must not need to know whether tracing is on —
        otherwise every span site grows an `if enabled` branch."""
        with get_tracer(__name__).start_as_current_span("free") as span:
            span.set_attribute("media_platform.task_name", "probe")  # must not raise


class TestQueueHopPropagation:
    """The property the whole feature exists for.

    Celery's instrumentation carries the context in message headers. These
    tests exercise the same W3C propagator it uses, at the two points that
    matter: injection where the API publishes, extraction where the worker
    consumes. If this breaks, nothing errors — you simply get two disconnected
    traces, which is exactly the silent failure worth pinning.
    """

    def test_context_injected_at_publish_is_recovered_at_consume(
        self, spans: InMemorySpanExporter
    ) -> None:
        propagator = TraceContextTextMapPropagator()
        tracer = get_tracer(__name__)

        # API side: a request span, whose context goes onto the message.
        headers: dict[str, str] = {}
        with tracer.start_as_current_span("POST /v1/videos/{id}/complete") as request_span:
            propagator.inject(headers)
            request_trace_id = request_span.get_span_context().trace_id

        assert "traceparent" in headers, "nothing to carry across the broker"

        # Worker side, a different process: rebuild the context and continue.
        context = propagator.extract(headers)
        with tracer.start_as_current_span("pipeline.probe", context=context) as task_span:
            task_trace_id = task_span.get_span_context().trace_id

        # One trace, two processes. Without propagation these differ, and the
        # API request and the work it caused become unrelatable.
        assert task_trace_id == request_trace_id

        finished = {s.name: s for s in spans.get_finished_spans()}
        assert finished["pipeline.probe"].parent is not None
        assert (
            finished["pipeline.probe"].parent.span_id
            == finished["POST /v1/videos/{id}/complete"].get_span_context().span_id
        )

    def test_a_message_without_context_starts_its_own_trace(
        self, spans: InMemorySpanExporter
    ) -> None:
        """Re-dispatch from the reconciliation sweep carries no original
        context, so it roots a new trace rather than failing. Losing the link
        to the first attempt is a known limitation (docs/observability.md), not
        a crash."""
        context = TraceContextTextMapPropagator().extract({})

        with get_tracer(__name__).start_as_current_span("pipeline.probe", context=context) as span:
            assert span.get_span_context().is_valid
            assert span.parent is None


class TestCeleryInstrumentation:
    def test_published_messages_carry_the_callers_trace_context(
        self, spans: InMemorySpanExporter
    ) -> None:
        """The propagator tests above show the mechanism works when called.
        This shows Celery actually calls it: the instrumentation must attach
        `traceparent` to the outgoing message without any code at the call
        site, because `queueing.CeleryTaskQueue` knows nothing about tracing.

        Runs against an in-memory broker, so it verifies the header injection
        and Celery's serialisation of it with no Redis and no Docker; the
        real-transport counterpart is tests/integration/test_tracing_flow.py.
        """
        from celery import Celery, signals

        from media_platform.core.tracing import instrument_libraries

        instrument_libraries()
        app = Celery("propagation-test", broker="memory://")
        published: list[dict[str, object]] = []

        def capture(headers: dict[str, object] | None = None, **_: object) -> None:
            published.append(dict(headers or {}))

        signals.before_task_publish.connect(capture, weak=False)
        try:
            with get_tracer(__name__).start_as_current_span("http.request") as request_span:
                expected = format(request_span.get_span_context().trace_id, "032x")
                app.send_task("pipeline.probe", args=["irrelevant"], queue="media")
        finally:
            signals.before_task_publish.disconnect(capture)

        assert published, "no message was published"
        traceparent = str(published[0].get("traceparent", ""))
        assert traceparent, "message carries no context — the trace breaks at the queue"
        # W3C traceparent is version-traceid-spanid-flags; the trace id has to
        # be the caller's, or the worker begins a new trace instead of joining.
        assert traceparent.split("-")[1] == expected


class TestLogCorrelation:
    def test_trace_and_span_ids_are_stamped_on_log_events(
        self, spans: InMemorySpanExporter
    ) -> None:
        """The join between logs and traces: an error line names its trace, so
        a known failure leads straight to the waterfall instead of a search."""
        with get_tracer(__name__).start_as_current_span("work") as span:
            event = add_trace_context(None, "info", {"event": "task_failed"})
            context = span.get_span_context()

        assert event["trace_id"] == format(context.trace_id, "032x")
        assert event["span_id"] == format(context.span_id, "016x")
        # W3C hex widths — trace UIs accept these verbatim as search keys.
        assert len(event["trace_id"]) == 32
        assert len(event["span_id"]) == 16

    def test_log_events_outside_a_span_are_untouched(self) -> None:
        """Most logs (startup, beat ticks) have no span; they must not gain
        empty or zero-valued trace fields that look like real ids."""
        event = add_trace_context(None, "info", {"event": "api_started"})

        assert "trace_id" not in event
        assert "span_id" not in event


class TestFailureRecording:
    def test_a_failed_task_span_carries_its_error(self, spans: InMemorySpanExporter) -> None:
        """A span that ends without its exception renders as a success, which
        is worse than no span at all."""
        with get_tracer(__name__).start_as_current_span("processor.probe") as span:
            record_exception(span, ValueError("no video stream"))

        finished = spans.get_finished_spans()[0]
        assert finished.status.status_code is trace.StatusCode.ERROR
        assert "no video stream" in (finished.status.description or "")
        assert finished.events[0].name == "exception"


class TestServiceNaming:
    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["celery", "worker", "-Q", "media,default"], "media-default"),
            (["celery", "worker", "--queues", "transcription"], "transcription"),
            (["celery", "beat", "--loglevel=INFO"], "beat"),
            (["celery", "worker"], ""),
        ],
    )
    def test_process_is_named_after_the_queues_it_consumes(
        self, monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: str
    ) -> None:
        """Every worker deployment runs the same image. One shared service name
        would collapse worker-media, worker-transcription and worker-analysis
        into a single row in the trace UI — hiding the per-pool distinction the
        one-deployment-per-queue design exists to make (ADR-0001)."""
        from media_platform.worker import celery_app

        monkeypatch.setattr("sys.argv", argv)
        monkeypatch.delenv("CELERY_QUEUES", raising=False)

        assert celery_app._queues_from_argv() == expected


class TestWorkerSignalWiring:
    """Regression: the workers ran untraced, and nothing reported an error.

    Tracing was configured on `worker_process_init` — a PREFORK-ONLY signal
    dispatched inside forked children. This platform runs `--pool=threads`
    everywhere by design (ADR-0001), so there are no children and the signal
    never fired: beat and the API traced correctly while the processes that
    actually execute tasks did not. The symptom was silence — the workers
    simply never appeared in the trace UI and every trace stopped at the queue.

    Found by running the stack and seeing only `media-platform-api` registered
    in Jaeger, so the wiring is asserted here rather than assumed.
    """

    def test_tracing_uses_a_signal_that_fires_for_every_pool_type(self) -> None:
        from celery.signals import worker_init, worker_process_init

        from media_platform.worker import celery_app

        # worker_init fires once in the main process for prefork, threads and
        # solo alike; it is the only worker signal that does.
        assert celery_app._configure_worker_tracing in [r() for _, r in worker_init.receivers]

        # worker_process_init stays wired, but only for fork-specific concerns:
        # a child inherits a socket-backed connection pool and a thread-backed
        # span exporter, and can use neither.
        assert celery_app._reset_child_process_state in [
            r() for _, r in worker_process_init.receivers
        ]

    def test_a_forked_child_rebuilds_rather_than_inherits(self) -> None:
        """The inherited provider must be forgotten, or the child ends up with
        one whose export thread is gone — configured-looking, silently lossy."""
        tracing._configured = True
        try:
            tracing.reset_tracing_after_fork()
            assert tracing._configured is False
            assert tracing._provider is None
        finally:
            tracing._configured = False


def test_configure_tracing_is_idempotent(settings_override: pytest.MonkeyPatch) -> None:
    """It is invoked from several entry points (API lifespan, worker init,
    beat init) and, under the threads pool, possibly more than once in one
    process. A second call must not stack a second provider."""
    settings_override.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    tracing._configured = False
    try:
        tracing.configure_tracing(service_name="test")
        tracing.configure_tracing(service_name="test")
    finally:
        tracing._configured = False
