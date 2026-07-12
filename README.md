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
Grafana: http://localhost:3000/d/media-platform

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

The platform exposes production-style metrics including:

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
* Architecture decisions are documented through ADRs.
* Infrastructure is validated through automated integration and chaos testing.

---

## Quality

* 98 unit tests
* 15 integration tests using real PostgreSQL, Redis, and MinIO containers
* Static analysis with Ruff and MyPy
* CI/CD through GitHub Actions
* Automated database migration verification
* Chaos demonstrations validating worker recovery and fault tolerance

---

## Performance

Measured with `scripts/benchmark.py`: 10 concurrent 60-second 720p videos
(14.5 MiB each) through the full 7-stage pipeline on a developer laptop
running the default Compose stack (3 worker pools, 5 worker threads total),
submissions paced by the default per-user back-pressure cap of 5 active jobs.

| Metric                                   | Result                                    |
| ---------------------------------------- | ----------------------------------------- |
| Jobs succeeded                            | 10/10                                     |
| Sustained throughput                      | 14.8 jobs/min (~15 min of video per min)  |
| End-to-end pipeline per video (avg / p95) | 14.7 s / 19.5 s                           |
| Upload throughput (presigned PUT)         | 42 MiB/s                                  |
| Slowest stage: transcode (avg)            | 4.3 s                                     |
| Transcription (avg)¹                      | 0.6 s                                     |
| API latency, p95 under load               | 43 ms                                     |
| Worker crash recovery (SIGKILL)²          | ≤ 60 s (redelivery timeout, dev config)   |
| Worker shutdown (SIGTERM)                 | zero interruption (warm shutdown)         |
| Test coverage                             | 98 unit / 15 integration                  |

¹ Synthetic tone audio — Whisper's VAD skips non-speech, so speech-dense
content costs more. ² The orphaned task is taken over on attempt 2 after the
Redis visibility timeout; production configs trade recovery latency for
longer task ceilings. Reproduce any of this: `python scripts/benchmark.py`,
`python scripts/chaos_demo.py`.

---

## Future Work

* Real-time status updates using Server-Sent Events or WebSockets
* ML-based highlight scoring
* Transactional Outbox pattern
* Distributed tracing with OpenTelemetry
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
| [Queue design](docs/queue-design.md) | Delivery semantics, the failure/recovery matrix, dead letters |
| [Database schema](docs/database-schema.md) | ER diagram, state machines, lock-ordering rules |
| [Kubernetes runbook](docs/kubernetes.md) | kind quickstart, topology rationale, pod-kill drills |
| [Tradeoffs & future work](docs/tradeoffs.md) | What was deliberately not built, and the six bugs live verification caught |
