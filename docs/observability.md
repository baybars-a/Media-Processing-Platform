# Observability

Three signals, each answering a question the others cannot. The design rule is
that every one of them is bounded and failure-isolated: **telemetry must never
be able to take down the thing it observes.**

| Signal | Answers | Where |
|---|---|---|
| Metrics | Is the system healthy? (aggregate) | Prometheus → Grafana |
| Traces | Where did *this* job's time go? | OTLP → Jaeger |
| Logs | What happened inside one process? | structlog JSON → stdout |

## The question that motivated tracing

> "This upload took 90 seconds. Why?"

Metrics say transcode averages 4.3s. Logs say what each process did. Neither
can tell you that *this* job sat in a backlogged queue for 40s and then spent
50s in ffmpeg — and those two diagnoses call for completely different actions
(scale the pool vs. change the encode). The work crosses a process boundary and
a time gap, so only a trace that survives the queue hop can answer it.

```
POST /v1/videos/{id}/complete          ← API process
├── db: INSERT jobs, tasks
├── celery.publish pipeline.probe      ← traceparent injected into the message
│
│   ······ queue wait (this gap is the answer, and no metric exposed it) ······
│
└── pipeline.probe                     ← worker process, trace CONTINUES
    ├── storage.download   (raw video)
    ├── processor.probe    (ffprobe)
    └── celery.publish x3  (transcode, thumbnail, extract_audio fan out)
```

Span attributes are chosen to be *searchable*, because the questions asked
during an incident are "show me everything for this video" and "show me every
retry": `media_platform.task_name`, `.video_id`, `.task_row_id`, `.attempt`,
`.asset_kind`, `.size_bytes`.

## Running it

Tracing is enabled by pointing at a collector; unset means off, no SDK
installed, nothing to run. The Compose stack ships Jaeger all-in-one:

```bash
docker compose up -d --wait
python scripts/smoke.py
# Jaeger UI — pick service "media-platform-api", find the trace, expand it
open http://localhost:16686
```

To run without a collector: `OTEL_EXPORTER_OTLP_ENDPOINT= docker compose up -d`.

Kubernetes ships no collector manifest, so it is disabled there by default —
pointing an exporter at an address nothing answers just produces a retry loop
and error logs. Set it in `infrastructure/kubernetes/config.yaml` once a
collector exists.

## Design decisions worth defending

**Opt-in by endpoint.** Tracing is a property of an environment, not of the
code. CI needs no collector, and a process with tracing off never imports the
SDK — measured, not assumed: importing it eagerly made the unit suite
noticeably slower for a cost every short-lived process would have paid for
nothing.

**Sampling defaults to 100%.** The usual reason to sample is request volume,
but the unit of interest here is a *job*: rare, expensive, heavy-tailed.
Sampling one in a hundred would preferentially throw away the slow outliers the
trace exists to explain. Parent-based, so a decision made at the API is
honoured by the worker instead of re-rolled halfway through a trace.
`OTEL_TRACES_SAMPLER_RATIO` exists for when volume changes that calculus.

**A dead collector cannot stall the app.** `BatchSpanProcessor` hands spans to
a background thread; if the collector is down they are dropped, never queued
into a request. Jaeger is deliberately absent from every `depends_on` in
docker-compose.yml for the same reason. This is the same rule as every other
outbound call in this codebase — see the connect-deadline work in
[tradeoffs](tradeoffs.md#bugs-found-by-running-the-system-not-by-tests).

**Service name per queue, not per image.** Every worker deployment runs the
same image. Naming them all `worker` would collapse worker-media,
worker-transcription and worker-analysis into one row in the trace UI, hiding
exactly the per-pool distinction ADR-0001 exists to create.

**`/metrics`, `/healthz` and `/readyz` are excluded from tracing.** They are
scraped by machines every few seconds; tracing them would bury real user
traffic and multiply export volume for no diagnostic value.

## Logs join to traces

Every log line emitted inside a span carries `trace_id` and `span_id` in W3C
hex, which trace UIs accept verbatim as search keys:

```json
{"event": "task_failed_permanently", "task_name": "probe",
 "trace_id": "1cfd62d9b77527ce100893be9768394a", "span_id": "f78d691a6f1327cc"}
```

This is the join that makes the pair useful rather than merely co-existing: an
error line names its trace, so "this job failed" leads straight to the
waterfall showing what it was doing at the time.

## Known limitation: re-dispatched tasks start a new trace

The reconciliation sweep (ADR-0006) re-dispatches from database rows, and those
rows do not store the original trace context. A task rescued by the sweep is
therefore traceable but not linked back to the request that created it.

The correct fix is an OTel **span link** to the original, which requires
persisting `traceparent` on the task row — a schema change, for a link that
only matters in the rare case the sweep fires. Deferred deliberately. It is
tested as a defined behaviour (a message with no context roots a new trace
rather than failing), not left to chance.

## Metrics and alerts

Unchanged by this work and documented in
[queue-design](queue-design.md): scrape-time platform gauges, per-worker task
histograms, route-template HTTP metrics, and the alert rules in
`infrastructure/prometheus/alerts.yml`. Two counters worth knowing:

- `platform_scrape_errors_total` — a sub-collector failed; metrics are partial
  rather than absent, and `MetricsScrapeDegraded` fires.
- `pipeline_enqueue_failures_total` — the broker refused a dispatch. The row is
  already committed, so the reconciliation sweep will re-send it; a sustained
  non-zero rate means work is starting late, not that work is lost.
