# System Architecture

> Status: Milestone 1 (design). Living document — updated as the system evolves.

## 1. What this system does

Users upload videos. The platform processes each video asynchronously through a
pipeline of independent workers (transcoding, thumbnailing, transcription,
captioning, highlight detection) and exposes the resulting assets through a REST
API. The interesting part is not the ML — it is the distributed, fault-tolerant
plumbing around it.

## 2. High-level architecture

```mermaid
flowchart TB
    Client[Client / Next.js frontend]

    subgraph ObjectStorage["Object storage (MinIO local / S3 prod)"]
        RawBucket[(raw uploads)]
        AssetBucket[(processed assets)]
    end

    API["API service (FastAPI)\nauth · uploads · jobs · assets"]
    Redis[(Redis\nCelery broker)]
    PG[(PostgreSQL\nsource of truth)]

    subgraph Workers["Worker deployments (Celery, one codebase, per-queue scaling)"]
        WMedia["media queue\nffmpeg: transcode, thumbnail, audio extract"]
        WTranscribe["transcription queue\nWhisper"]
        WAnalysis["analysis queue\ncaptions, highlights"]
    end

    Client -- "1. POST /v1/uploads" --> API
    API -- "2. presigned PUT URL" --> Client
    Client -- "3. upload bytes directly" --> RawBucket
    Client -- "4. confirm upload" --> API
    API -- "5. persist job + tasks" --> PG
    API -- "6. enqueue pipeline" --> Redis
    Redis --> WMedia & WTranscribe & WAnalysis
    Workers -- read raw / write assets --> ObjectStorage
    Workers -- task state transitions --> PG
    Client -- "poll GET /v1/jobs/{id}" --> API
    API -- read state --> PG
```

## 3. Components and responsibilities

| Component | Responsibility | Explicitly NOT responsible for |
|---|---|---|
| **API service** (FastAPI) | AuthN/AuthZ, request validation, presigned-URL brokering, job orchestration (creating the task DAG), status reads, asset listing/download URLs | Moving video bytes; executing processing work |
| **Job service** (module inside API) | Job lifecycle: create job + task rows, enqueue Celery canvas, expose status. A module, not a network service — see ADR-0001 | Running tasks |
| **Worker service** (Celery) | Executing processing tasks; transitioning task state in PostgreSQL; writing assets to object storage; retries with backoff | Business decisions; serving HTTP (except health/metrics endpoints later) |
| **Redis** | Celery message broker. Transient coordination only | Being a database. If Redis is wiped, jobs are re-derivable from PostgreSQL |
| **PostgreSQL** | Source of truth: users, videos, jobs, tasks, assets. All status reads come from here — see ADR-0004 | Storing media bytes or large transcripts |
| **Object storage** (MinIO / S3) | Raw uploads and processed assets, addressed by key; presigned upload/download | Queryable metadata (lives in PostgreSQL) |
| **Frontend** (Next.js) | Upload UX, job progress, asset playback. Thin client over the API. Built late (Milestone 8) — it must never contain business logic | Anything the API can do |

## 4. The processing pipeline (DAG)

A job is not one task — it is a small DAG. Transcoding does not depend on
transcription; captions and highlights depend on the transcript.

```mermaid
flowchart LR
    U[video uploaded] --> T1[transcode]
    U --> T2[thumbnail]
    U --> T3[extract audio]
    T3 --> T4[transcribe / Whisper]
    T4 --> T5[generate captions]
    T4 --> T6[detect highlights]
```

Orchestration uses Celery canvas (groups/chains/chords). Every node is also a
`tasks` row in PostgreSQL with its own state machine, so a job's status is the
aggregate of its task states — queryable without touching Celery internals.

## 5. Upload flow (sequence)

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant S as Object storage
    participant P as PostgreSQL
    participant R as Redis
    participant W as Worker

    C->>A: POST /v1/uploads {filename, size, content_type}
    A->>P: INSERT video (status=pending_upload)
    A-->>C: {video_id, upload_url (presigned PUT)}
    C->>S: PUT bytes (direct, API never sees them)
    C->>A: POST /v1/videos/{id}/complete
    A->>S: HEAD object (verify it exists, size matches)
    A->>P: video→uploaded; INSERT job + tasks (pending)
    A->>R: enqueue pipeline canvas
    A-->>C: {job_id, status=queued}
    W->>R: reserve task
    W->>P: task→running
    W->>S: read raw, write asset
    W->>P: task→succeeded (job derived)
    C->>A: GET /v1/jobs/{job_id} (poll)
    A->>P: read job + tasks
    A-->>C: aggregated status
```

Why presigned URLs and not multipart upload through the API: see ADR-0003.

## 6. Technology choices (justification)

| Choice | Why | Rejected alternative and why |
|---|---|---|
| **FastAPI** | Async-native, Pydantic validation at the boundary, OpenAPI for free, dominant in modern Python backend roles | Flask (sync-first, validation bolted on); Django (ORM/admin weight we don't need for an API-only service) |
| **Celery + Redis** | Mature retry/routing/canvas semantics; Redis doubles as cache later; industry-standard vocabulary for interviews | SQS (couples local dev to AWS), RabbitMQ (better delivery guarantees but second stateful service to operate — revisit if needed), Kafka (a log, not a work queue; wrong tool), arq/Dramatiq (lighter but weaker orchestration primitives). Full analysis in ADR-0002 |
| **PostgreSQL** | Relational fits the domain (users→videos→jobs→tasks→assets); transactions for state transitions; enums, JSONB for asset metadata | MongoDB — no schema pressure justifies giving up joins and transactions here |
| **SQLAlchemy 2.0 + Alembic** | Typed ORM, explicit sessions, first-class migrations | Raw SQL everywhere (no migration story); Django ORM (brings Django) |
| **MinIO locally / S3 in prod** | Identical API surface (boto3 against both), so zero code change between dev and prod | Local filesystem volumes — breaks the moment there are two workers on different hosts |
| **ffmpeg** | The industry standard; there is no serious alternative | — |
| **faster-whisper** | CTranslate2 backend, ~4x faster than openai/whisper on CPU, same accuracy | openai/whisper reference implementation (slow on CPU dev machines) |
| **Docker Compose → Kubernetes** | Compose for the dev loop; k8s for real orchestration (HPA, probes, rolling deploys) in Milestone 7 | Skipping Compose and going straight to k8s — miserable inner dev loop |
| **uv + ruff + mypy + pytest** | Modern, fast Python toolchain; strict typing is a stated goal | pip/poetry (slower), black+flake8+isort (ruff replaces all three) |

## 7. Service topology and Docker architecture

One Python codebase, **two deployables** (ADR-0001):

- **`api` image** — FastAPI under uvicorn. No ffmpeg, no ML weights. Small, fast to build and roll.
- **`worker` image** — Celery worker. Includes ffmpeg and ML dependencies. Same image runs any queue; the queue name is a runtime argument (`celery worker -Q media`), which is exactly how it will scale per-queue in Kubernetes.

Dependency groups in `pyproject.toml` (`api`, `worker`, `ml`) keep each image
minimal. Compose (Milestone 2) runs: `api`, `worker-media`, `redis`, `postgres`,
`minio` — later adding `worker-transcription`, `worker-analysis`, `prometheus`,
`grafana`.

## 8. Cross-cutting decisions

- **State machine, enforced**: task transitions are validated (`PENDING → QUEUED → RUNNING → SUCCEEDED | FAILED | CANCELLED`, with `RUNNING → QUEUED` on retry). Illegal transitions raise — no silent state corruption.
- **Idempotent tasks**: every task must be safe to run twice (deterministic output keys, upsert semantics), because with `acks_late=True` a crashed worker's task is redelivered. See ADR-0004.
- **DB is the source of truth for status** — never Celery's result backend. See ADR-0004.
- **Config via environment variables** only (pydantic-settings), 12-factor. No config files that differ between environments.
- **Structured logging** (JSON in containers) with `job_id`/`task_id`/`video_id` bound to every log line — this is what makes distributed debugging possible.
- **API versioning** from day one: everything under `/v1`.

## 9. Known tradeoffs (accepted, revisit-able)

| Tradeoff | Accepted because | Revisit when |
|---|---|---|
| Redis broker can lose in-flight messages on hard crash | Jobs are reconstructable from PostgreSQL; a reconciliation sweep (Milestone 5) re-enqueues stuck tasks | Delivery guarantees become a hard requirement → RabbitMQ |
| Client polls for status | Simple, cacheable, stateless | UX demands push → SSE (cheaper than WebSockets for one-way status) |
| Workers share the API's database models | One codebase (ADR-0001); a repository layer keeps coupling narrow | Teams/services actually diverge → extract a shared client library or API-only access |
| No API gateway / rate limiting initially | One public service; gateway adds nothing yet | Multiple public services or abuse pressure → ingress-level rate limiting (Milestone 7) |
