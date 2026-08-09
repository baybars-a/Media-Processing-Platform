# Distributed Media Processing Platform

A cloud-native distributed system for asynchronous media processing with AI-powered enrichment. Built to demonstrate production backend engineering, fault tolerance, scalable worker orchestration, and cloud-native deployment rather than machine learning research.

---

## Why It Exists

Large media processing workloads cannot reliably run inside a traditional request-response lifecycle. Long-running operations such as transcoding, transcription, caption generation, and analysis require asynchronous execution, failure recovery, and independent scaling.

This platform separates ingestion, orchestration, and processing into independent components that continue operating correctly even when workers crash, messages are lost, or infrastructure is restarted.

---

## Key Features

*   Direct browser-to-object-storage uploads using presigned URLs (API never handles video bytes)
*   Distributed asynchronous processing pipeline using Celery and Redis
*   Fault-tolerant execution with idempotent tasks and automatic recovery
*   PostgreSQL as the durable source of truth for all job and task state
*   AI-powered transcription using faster-whisper
*   Automatic caption generation and highlight detection
*   Kubernetes deployment with autoscaling (KEDA)
*   Prometheus metrics and Grafana dashboards
*   Comprehensive testing (unit + integration + chaos scenarios)

---

## Quickstart

```bash
docker compose up -d --wait      # full stack: api, workers, dashboard, monitoring
python scripts/smoke.py          # end-to-end proof: real video in, six assets out
python scripts/chaos_demo.py     # kill a worker mid-task, watch the job recover
python scripts/benchmark.py      # measure it yourself
```

Dashboard: http://localhost:3001 · API docs: http://localhost:8000/docs ·
Grafana: http://localhost:3000/d/media-platform · Traces: http://localhost:16686

---

## Architecture

```
Browser
    │
    ▼
Next.js Dashboard
    │
    ▼
FastAPI API
    │
    ├──────────────► PostgreSQL
    │
    ├──────────────► Redis Queue
    │
    └──────────────► Object Storage (MinIO / S3)

                         ▲
                         │
             ┌───────────┼───────────┐
             │           │           │
      Media Workers  Transcription  Analysis
                        Workers      Workers
```

---

## Processing Pipeline

```
Upload
    │
    ▼
  Probe (validate untrusted input, record duration)
    │
    ├────────────┬────────────┐
    ▼            ▼            ▼
Transcode   Thumbnail   Extract Audio
                             │
                             ▼
                       Transcription
                             │
                     ┌───────┴────────┐
                     ▼                ▼
                Captions        Highlights
```

Each stage executes independently through asynchronous workers and only begins when its dependencies have successfully completed.

---

## Reliability Design

The platform is designed around a simple principle:

> **Redis transports work. PostgreSQL owns truth.**

Instead of treating the queue as the authoritative source of state, every task transition is committed to PostgreSQL. Redis simply delivers work between workers.

This enables:

* At-least-once execution
* Safe duplicate processing through idempotent tasks
* Automatic recovery after worker crashes
* Recovery after lost queue messages
* Reliable retries with exponential backoff
* Cooperative cancellation
* State reconciliation through scheduled repair sweeps

---

## Observability

Three signals, each answering a question the others cannot — and every one of
them bounded, because telemetry must never be able to take down the thing it
observes. Full detail in [docs/observability.md](docs/observability.md).

**Distributed tracing that survives the queue.** The question a user actually
asks is *"this upload took 90 seconds — why?"*. Metrics give aggregates, logs
stop at a process boundary; neither can separate "waited 40s in a backlogged
queue" from "spent 50s in ffmpeg", and those call for opposite responses.
Trace context is propagated through Redis in the message headers, so an API
request and every task it causes are one trace:

```
POST /v1/videos/{id}/complete
├── db: INSERT jobs, tasks
├── celery.publish pipeline.probe     ← traceparent onto the message
│   ····· queue wait — the gap no metric exposed ·····
└── pipeline.probe                    ← worker process, same trace
    ├── storage.download
    ├── processor.probe
    └── celery.publish x3             ← the DAG fans out
```

Every log line inside a span carries its `trace_id`, so a failure log leads
straight to the waterfall instead of a search.

The platform also exposes production-style metrics including:

* Queue depth
* Active jobs
* Processing latency
* Worker throughput
* Failure rate
* Stuck task detection
* HTTP latency
* API error rate

Metrics are visualized using Grafana dashboards with alerting rules for degraded system health.

---

## Technology Stack

**Backend**

* Python 3.12
* FastAPI
* SQLAlchemy
* Alembic

**Distributed Systems**

* Celery
* Redis
* PostgreSQL

**AI**

* faster-whisper
* FFmpeg

**Cloud & DevOps**

* Docker
* Docker Compose
* Kubernetes
* KEDA
* MinIO / AWS S3
* GitHub Actions

**Monitoring**

* Prometheus
* Grafana
* OpenTelemetry
* Jaeger

**Frontend**

* Next.js
* React

---

## Engineering Highlights

* Browser uploads directly to object storage using presigned URLs.
* API remains lightweight by never streaming media files.
* Independent worker pools scale separately based on queue depth.
* Every task is idempotent and safe to retry.
* Worker crashes are automatically recovered without data loss.
* State machines enforce valid task transitions.
* Every outbound call carries an explicit deadline, so a partitioned dependency
  degrades the API proportionally instead of exhausting its threadpool.
* Authorization has exactly one implementation; routes cannot re-derive it.
* Redis-backed rate limiting on the unauthenticated, CPU-expensive auth routes
  — shared across replicas, and it does not believe `X-Forwarded-For` unless
  told how many proxies to trust.
* Workloads satisfy Pod Security Standards *restricted*, enforced in CI by a
  manifest policy check rather than by review.
* Architecture decisions are documented through ADRs.
* Infrastructure is validated through automated integration and chaos testing.

---

## Quality

* 160 unit tests, hermetic by construction — no network, no Docker, seconds to run
* 17 integration tests against real PostgreSQL, Redis, and MinIO containers,
  driving a live Celery worker subprocess
* Static analysis with Ruff (incl. bugbear and bandit rules) and `mypy --strict`
* CI: lint, types, both suites, frontend typecheck and build, dependency audit,
  a Kubernetes manifest policy check, and all three image builds
* Automated database migration verification
* Chaos demonstrations validating worker recovery and fault tolerance

The unit suite being hermetic is a deliberate property, not an accident of
scale: it previously hung forever on any machine where a database port
blackholed instead of refusing. That defect turned out to be a production
availability bug too — see
[tradeoffs](docs/tradeoffs.md#bugs-found-by-running-the-system-not-by-tests).

---

## Performance

Measured with `scripts/benchmark.py`: 10 concurrent 60-second 720p videos
(14.5 MiB each) through the full 7-stage pipeline on a developer laptop
running the default Compose stack (3 worker pools, 5 worker threads total,
tracing enabled), submissions paced by the default per-user back-pressure cap
of 5 active jobs.

| Metric                                    | Result                                   |
| ----------------------------------------- | ---------------------------------------- |
| Jobs succeeded                             | 10/10                                    |
| Sustained throughput                       | 11.9 jobs/min (~12 min of video per min) |
| End-to-end pipeline per video (avg / p95)  | 18.6 s / 27.0 s                          |
| Queue wait (dispatch → worker pickup, avg) | 4.5 s                                    |
| Upload throughput (presigned PUT)³         | 28 MiB/s                                 |
| Slowest stage: transcode (avg)             | 5.4 s                                    |
| Transcription (avg)¹                       | 0.8 s                                    |
| API latency, p95 under load⁴               | 49 ms                                    |
| Worker crash recovery (SIGKILL)²           | ≤ 60 s (redelivery timeout, dev config)  |
| Worker shutdown (SIGTERM)                  | zero interruption (warm shutdown)        |
| Test coverage                              | 160 unit / 17 integration                |

Numbers are from a single representative run on a warm stack, and the slower
of two consecutive runs was taken wherever they differed. Throughput varied
between 11.9 and 13.0 jobs/min across runs on the same machine; treat these as
the shape of the system, not a spec sheet.

¹ Synthetic tone audio — Whisper's VAD skips non-speech, so speech-dense
content costs more. ² The orphaned task is taken over on attempt 2 after the
Redis visibility timeout; production configs trade recovery latency for
longer task ceilings. ³ Host → MinIO through Docker Desktop's network stack;
the noisiest metric here, observed between 28 and 40 MiB/s. ⁴ From the
platform's own `http_request_duration_seconds` histogram via Prometheus, not
from `benchmark.py` — that script measures the pipeline, not the API.

Reproduce: `python scripts/smoke.py` to warm the stack, then
`python scripts/benchmark.py`; `python scripts/chaos_demo.py` for the
crash-recovery row.

---

## Future Work

* Real-time status updates using Server-Sent Events or WebSockets
* ML-based highlight scoring
* Transactional Outbox pattern
* Span links joining a re-dispatched task back to its original trace
* Multi-region object storage
* Clip generation and social-media export

---

## Project Goal

This project was built to explore the engineering challenges behind long-running distributed workloads rather than machine learning itself. The emphasis is on reliable asynchronous processing, fault tolerance, cloud-native deployment, and production-quality backend architecture—the kinds of systems that power large-scale media platforms and internal infrastructure services.

---

## Going Deeper

| Document | Contents |
|---|---|
| [Architecture](docs/architecture.md) & [ADRs](docs/adr/) | Component responsibilities, data flows, and every major decision with the alternatives it beat |
| [Observability](docs/observability.md) | Metrics vs. traces vs. logs, tracing across the queue boundary, and why telemetry can never stall the app |
| [Queue design](docs/queue-design.md) | Delivery semantics, the failure/recovery matrix, dead letters |
| [Database schema](docs/database-schema.md) | ER diagram, state machines, lock-ordering rules |
| [Kubernetes runbook](docs/kubernetes.md) | kind quickstart, topology rationale, pod-kill drills |
| [Tradeoffs & future work](docs/tradeoffs.md) | What was deliberately not built, and the six bugs live verification caught |
