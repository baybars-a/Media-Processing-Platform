# ADR-0007: OpenTelemetry tracing, propagated across the queue

## Status

Accepted.

## Context

The platform already had two of the three telemetry signals and they answered
two different questions well:

- **Metrics** (ADR-0006 era, Milestone 6) answer *is the system healthy* —
  queue depth, per-stage duration histograms, failure rates. Aggregate.
- **Logs** (structlog, JSON, context-bound) answer *what happened inside one
  process* for one request or one task.

Neither answers the question that actually gets asked when a user complains:
**"this specific job took 90 seconds — where did the time go?"**

That question is hard here specifically because the work crosses a process
boundary and a time gap. A request arrives at the API, commits rows, and
publishes to Redis. Some worker — a different process, on a different host,
possibly minutes later — consumes the message. `TASK_DURATION` says transcode
averages 4.3s; it cannot tell you that *this* job waited 40s in a backlogged
queue and then spent 50s in ffmpeg because the pool was oversubscribed. The two
diagnoses call for completely different responses, and the existing signals
cannot distinguish them.

The `request_id` bound into logs stops at the API. Nothing carried it across
the broker, so a job's logs were already two disconnected sets.

## Decision

Adopt OpenTelemetry, and propagate trace context **through the broker** so an
API request and every task it causes form one trace.

1. **OTel rather than a vendor SDK or a bespoke correlation id.** A bespoke id
   threaded through task arguments would answer the correlation question but
   not the timing one, and would need hand-built span nesting to show where
   time went. OTel is the vendor-neutral standard: the app emits OTLP and the
   operator points it at Jaeger, Tempo, Honeycomb, or a collector that fans out
   — a choice this project has no business making for its deployer.

2. **Propagation via Celery instrumentation, not via task arguments.**
   `opentelemetry-instrumentation-celery` injects W3C `traceparent` into
   message headers on publish and extracts it on consume. Putting the context
   in task *arguments* would have changed the task signature, leaked telemetry
   into the domain contract, and broken the reconciliation sweep's ability to
   re-dispatch a row (it reconstructs arguments from the database, where a
   stale trace context has no business being).

3. **Opt-in by endpoint.** With `OTEL_EXPORTER_OTLP_ENDPOINT` unset, the SDK is
   never installed and `get_tracer` returns the API's no-op tracer. Tracing is
   a property of an environment, not of the code, and CI must not need a
   collector.

4. **Sampling defaults to 1.0.** The usual argument for sampling is request
   volume, but the interesting unit here is a *job*: rare, expensive, and
   heavy-tailed. Sampling one in a hundred would preferentially discard the
   slow outliers a trace exists to explain. Parent-based, so a decision made at
   the API is honoured downstream rather than re-rolled mid-trace.

5. **Service name per queue, not per image.** All worker deployments run one
   image; naming them all `worker` would collapse worker-media,
   worker-transcription and worker-analysis into one row and hide exactly the
   per-pool distinction that ADR-0001 exists to create.

6. **Logs carry `trace_id`/`span_id`.** A structlog processor stamps them when
   a span is active. This is the join that makes the pair useful rather than
   merely co-existing: an error log names its trace.

## Consequences

**Good.** "Where did this job's time go" is now a waterfall: HTTP request →
publish → queue wait → claim → `storage.download` → `processor.transcode` →
`storage.upload` → commit. Queue wait becomes visible as the gap between
publish and claim, which no metric exposed. Failures attach the exception to
the span. An error log leads to the trace by id.

**Cost.** Five runtime dependencies, and the SDK is imported only when enabled
(a measurable startup cost otherwise, for a process that would never export).
Collector operation is now someone's job — though a dead collector drops spans
on a background thread and cannot stall the app, which is the same rule every
other outbound call here follows.

**Known limitation: re-dispatched tasks start a new trace.** The reconciliation
sweep (ADR-0006) re-dispatches from database rows, and those rows do not store
the original trace context. So a task rescued by the sweep is traceable, but
not linked back to the request that first created it. The correct fix is a
span *link* — which requires persisting `traceparent` on the task row, i.e. a
schema change — and the link is only interesting in the rare case the sweep
fires at all. Deferred deliberately; the limitation is documented rather than
papered over.

## Alternatives considered

- **Correlation id in task args.** Cheaper, no dependencies, and answers
  "which logs belong together" — but not "where did the time go", which is the
  actual question. Would also pollute the task signature.
- **Vendor agent (Datadog, New Relic).** Less setup, more lock-in, and a
  licence this project cannot assume its reader has.
- **Metrics only, with more histograms.** Aggregates cannot explain an
  individual slow job, and per-job labels would explode cardinality — the exact
  mistake `api/metrics.py` already avoids by labelling route templates rather
  than paths.
