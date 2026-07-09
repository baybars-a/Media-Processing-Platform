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
docker compose up -d --wait     # postgres, redis, minio, migrations, api, 3 worker pools
python scripts/smoke.py         # register → presigned upload → job → workers → succeeded
```

Interactive API docs: http://localhost:8000/docs · MinIO console: http://localhost:9001

Default ports taken? Host ports are parameterized:
`API_PORT=18000 MINIO_PORT=19000 docker compose up -d --wait`, then
`python scripts/smoke.py --api http://localhost:18000`.

Local development without Docker: `cd backend && uv sync --all-extras`, copy
`.env.example` to `.env`, then `uv run pytest` (unit) or
`uv run pytest -m integration` (spins real Postgres/Redis/MinIO via
testcontainers — needs Docker).

## Status

| Milestone | State |
|---|---|
| 1 — Foundation (architecture & design) | ✅ complete |
| 2 — Distributed processing skeleton (API, queue, workers, DAG, auth, CI) | ✅ complete |
| 3 — Video processing (ffmpeg) | ⏳ next |
| 4 — AI integration (Whisper, captions, highlights) | — |
| 5 — Scalability & resilience | — |
| 6 — Observability (Prometheus/Grafana) | — |
| 7 — Kubernetes | — |
| 8 — Frontend & polish | — |

Milestone 2 runs the full distributed loop with placeholder processors: the
DAG (probe → transcode ∥ thumbnail ∥ extract_audio → transcribe → captions ∥
highlights) executes across three independently scaled worker pools, with
state machines, retries, and idempotent at-least-once execution — ffmpeg and
Whisper drop into the same task contract in Milestones 3–4.

## Stack

FastAPI · Celery · Redis · PostgreSQL · SQLAlchemy 2 + Alembic · MinIO/S3 ·
ffmpeg · faster-whisper · Docker/Compose · Kubernetes · GitHub Actions ·
Prometheus + Grafana · uv · ruff · mypy · pytest
