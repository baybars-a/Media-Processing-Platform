# Distributed Media Processing Platform

A cloud-native distributed system that processes uploaded videos through an
asynchronous pipeline of independent workers — transcoding, thumbnailing,
transcription (Whisper), caption generation, and highlight detection — with the
emphasis on **production infrastructure**: queue-based orchestration, fault
tolerance, idempotent at-least-once processing, observability, and Kubernetes
deployment. The ML is integrated, not the point.

## Architecture at a glance

```mermaid
flowchart LR
    C[Client] -->|metadata| API[FastAPI]
    C -->|"bytes (presigned PUT)"| S[(MinIO / S3)]
    API --> PG[(PostgreSQL\nsource of truth)]
    API -->|enqueue| R[(Redis)]
    R --> W["Celery workers\nqueues: media · transcription · analysis"]
    W --> S
    W --> PG
```

Key decisions (each has an ADR in [`docs/adr/`](docs/adr/)):

- **One codebase, two deployables** — API image and worker image; "worker
  services" are Celery queues scaled independently, not separate repos (ADR-0001)
- **Celery + Redis** as a lossy transport over a durable PostgreSQL ledger,
  with a reconciliation sweep for recovery (ADR-0002)
- **Presigned URL uploads** — video bytes never pass through the API (ADR-0003)
- **DB is the source of truth for job state; every task is idempotent**
  because at-least-once delivery makes duplicates normal (ADR-0004)

## Documentation

| Document | Contents |
|---|---|
| [Architecture](docs/architecture.md) | System diagram, components, data flows, tech justification, tradeoffs |
| [ADRs](docs/adr/) | The decisions above, with alternatives and consequences |
| [API design](docs/api-design.md) | REST contract, auth, error model, pagination |
| [Database schema](docs/database-schema.md) | ER diagram, enums, indexes, concurrency rules |
| [Queue design](docs/queue-design.md) | Queues, DAG orchestration, retries, failure matrix, back-pressure |
| [Roadmap](docs/roadmap.md) | Milestones with exit criteria |

## Repository layout

```
backend/                  Python monorepo package → two Docker images
  src/media_platform/
    api/                  FastAPI app: routers (v1), dependencies, middleware
    core/                 config (pydantic-settings), logging, security
    db/                   engine, sessions, Alembic migrations
    models/               SQLAlchemy ORM models
    schemas/              Pydantic request/response DTOs
    services/             business logic (jobs, uploads) — framework-free
    storage/              object-storage client abstraction (MinIO/S3)
    worker/               Celery app, task definitions, processors (ffmpeg, whisper)
  tests/                  unit/ (no I/O) and integration/ (real Postgres/Redis)
frontend/                 Next.js client (Milestone 8)
infrastructure/
  docker/                 Dockerfiles (api, worker)
  kubernetes/             manifests / Helm chart (Milestone 7)
docs/                     architecture, ADRs, designs, roadmap
.github/workflows/        CI: lint, typecheck, test (Milestone 2)
```

## Quickstart

```bash
docker compose up -d --wait     # full stack: api, workers, beat, frontend, monitoring
python scripts/smoke.py         # real video → 6 assets incl. transcript+captions; corrupt file → clean failure
python scripts/chaos_demo.py    # kill a worker mid-task and watch the job recover
```

Then open the **dashboard at http://localhost:3001** — register, upload a
video, watch the pipeline chips light up, play the result with captions.

Interactive API docs: http://localhost:8000/docs · MinIO console:
http://localhost:9001 · Prometheus: http://localhost:9090 · Grafana dashboard:
http://localhost:3000/d/media-platform (anonymous viewer enabled in dev)

**Observability**: the API serves `/metrics` (request rate/latency by route
template plus platform gauges computed at scrape time from Redis queue depths
and the PostgreSQL ledger — jobs/tasks/videos by status, stuck-task count);
each worker serves its own `:9100` (task duration histograms, executions by
outcome, sweep counters). The Grafana dashboard and Prometheus alert rules
(stuck tasks, dead-letter growth, queue backlog, API 5xx rate, dead targets)
are committed under [infrastructure/](infrastructure/) — dashboards as code.

Default ports taken? Host ports are parameterized:
`API_PORT=18000 MINIO_PORT=19000 docker compose up -d --wait`, then
`python scripts/smoke.py --api http://localhost:18000`.

Local development without Docker: `cd backend && uv sync --all-extras`, copy
`.env.example` to `.env`, then `uv run pytest` (unit) or
`uv run pytest -m integration` (spins real Postgres/Redis/MinIO via
testcontainers — needs Docker).

## Fault tolerance, demonstrated live

`scripts/chaos_demo.py` uploads a 60-second video, waits until a worker is
mid-`transcode`, and **kills the worker container**. Real output:

```
>>> 'thumbnail' is RUNNING on worker-media. Killing the worker NOW. <<<
$ docker compose kill worker-media
$ docker compose up -d worker-media
  running   ... extract_audio=running(a1) transcode=running(a1) ...   ← stuck: worker is dead
  running   ... (Redis visibility timeout counting down) ...
  succeeded ... extract_audio=succeeded(a2) transcode=succeeded(a2) ...  ← taken over, attempt 2

CHAOS DEMO PASSED: worker killed mid-task; job completed with zero data loss.
```

Why it works: `acks_late` means a dead worker's message is redelivered after
the visibility timeout; the redelivery *takes over* the still-`RUNNING` task
row (bounded by `max_attempts`); deterministic output keys make the re-run
overwrite, not duplicate (ADR-0002/0004).

The rest of the failure story (Milestone 5): a beat-scheduled
**reconciliation sweep** re-dispatches tasks whose broker message was lost
entirely (crash between commit and enqueue, Redis wipe) — the queue is lossy
transport over a durable PostgreSQL ledger. Failed tasks surface in a
**dead-letter view** (`GET /v1/jobs/dead-letters`); replay is a fresh job
(`POST /v1/videos/{id}/jobs`). Jobs are **cancellable** (cooperative:
in-flight work finishes, nothing new dispatches, the upload becomes
re-runnable), acceptance is bounded per user (**429** over the cap), and
abandoned uploads expire automatically.

## Status

| Milestone | State |
|---|---|
| 1 — Foundation (architecture & design) | ✅ complete |
| 2 — Distributed processing skeleton (API, queue, workers, DAG, auth, CI) | ✅ complete |
| 3 — Video processing (ffmpeg pipeline, assets, fault-tolerance demo) | ✅ complete |
| 4 — AI integration (Whisper transcription, WebVTT captions, highlights) | ✅ complete |
| 5 — Scalability & resilience (reconciliation, DLQ view, cancel/re-run, back-pressure) | ✅ complete |
| 6 — Observability (Prometheus, Grafana dashboard + alerts as code) | ✅ complete |
| 7 — Kubernetes (manifests, probes, HPA/KEDA, verified on kind incl. pod-kill chaos) | ✅ complete |
| 8 — Frontend & polish (Next.js dashboard, tradeoffs doc) | ✅ complete |

All eight milestones are done. [docs/tradeoffs.md](docs/tradeoffs.md) is the
closing document: deliberate tradeoffs, the six bugs live verification caught,
future work, and the interview talking points this project supports.

Kubernetes deployment: `kubectl apply -k infrastructure/kubernetes` — see the
[runbook](docs/kubernetes.md) for the kind quickstart, the topology table, and
the two pod-kill drills (SIGTERM → graceful shutdown finishes in-flight work;
SIGKILL → takeover on attempt 2). Worker autoscaling keys on **queue depth**
via KEDA (`infrastructure/kubernetes/optional/`), not CPU — a backlogged idle
queue shows low CPU exactly when you need replicas.

The full pipeline: `probe` validates the untrusted upload (ffprobe) and
records duration → `transcode` (browser-ready H.264 720p `+faststart`) ∥
`thumbnail` ∥ `extract_audio` (16 kHz mono WAV) → `transcribe`
(**faster-whisper**, int8 on CPU, VAD-filtered; the model loads once per
worker process and caches in a named volume) → `generate_captions` (WebVTT
from transcript segments) ∥ `detect_highlights` (transparent heuristics:
speech density, punctuation energy, emphasis vocabulary → merged, clamped
clip windows with scores and reasons). Every asset is a DB row pointing at
object storage, downloadable via presigned URL. A silent video yields an
empty transcript and *succeeds* — speechless audio is a valid outcome, not a
failure. Highlight detection is heuristic by design (roadmap: swap in ML
behind the same processor contract when justified).

## Stack

FastAPI · Celery · Redis · PostgreSQL · SQLAlchemy 2 + Alembic · MinIO/S3 ·
ffmpeg · faster-whisper · Docker/Compose · Kubernetes · GitHub Actions ·
Prometheus + Grafana · uv · ruff · mypy · pytest
