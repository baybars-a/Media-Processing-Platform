# Development Roadmap

Each milestone ends in a fully working, tested, documented state. We do not
start milestone N+1 with milestone N half-done.

## Milestone 1 — Foundation (current)

Architecture, ADRs, API/DB/queue design, repository skeleton, roadmap.
**Exit criteria**: design docs reviewed; repo initialized; no application code.

## Milestone 2 — Distributed processing skeleton

FastAPI + PostgreSQL + Redis + Celery + MinIO under Docker Compose.
Auth (register/login/JWT) · presigned upload flow · job + task rows · one
placeholder task per queue proving routing · polling endpoint · Alembic ·
structured logging · pytest (unit + integration against real Postgres/Redis via
testcontainers) · ruff + mypy · CI (GitHub Actions: lint, typecheck, test).
**Exit criteria**: upload a file → watch job go `queued → running → succeeded`
via the API, with tests and CI green. No real processing yet.

## Milestone 3 — Video processing

`probe` (ffprobe validation of untrusted input), `transcode` (H.264 720p),
`thumbnail`, asset rows + presigned downloads, retry semantics with
transient/permanent error distinction, processing-time tracking.
**Exit criteria**: real video in → compressed video + thumbnail out; corrupt
file fails cleanly with a useful error; kill a worker mid-task and watch the
job recover.

## Milestone 4 — AI integration

`extract_audio` → `transcribe` (faster-whisper) → transcript asset;
`generate_captions` (WebVTT from transcript segments); `detect_highlights`
(heuristics first — audio energy, speech density, keyword scoring — the ML
upgrade is a later swap behind the same task contract).
**Exit criteria**: full DAG runs end-to-end; captions playable against the
compressed video.

## Milestone 5 — Scalability & resilience

Multiple workers per queue · graceful shutdown (finish or requeue on SIGTERM) ·
reconciliation sweep for stuck tasks · dead-letter queue + replay · job
cancellation · back-pressure (per-user job caps, load shedding) · upload
expiry sweep · chaos-style tests (kill Redis, kill workers, duplicate
deliveries).
**Exit criteria**: documented failure drill — each row of the failure matrix in
`queue-design.md` demonstrably handled.

## Milestone 6 — Observability

Prometheus metrics (API latency, queue depth, task duration/failure by name,
worker utilization, DB pool) · Grafana dashboards committed as code · alert
rules (DLQ growth, stuck-task count, p95 latency).
**Exit criteria**: a stranger can diagnose a failing worker from the dashboard
alone.

## Milestone 7 — Kubernetes

Manifests (or Helm chart) for api/workers/redis/postgres/minio · Ingress ·
liveness/readiness probes wired to `/healthz` `/readyz` · HPA on queue depth
(custom metric) for workers, CPU for API · PVCs · resource requests/limits ·
graceful termination verified under rolling deploys.
**Exit criteria**: platform runs on a local cluster (kind/k3d); killing pods
mid-job loses nothing.

## Milestone 8 — Frontend & polish

Next.js: upload with progress, job status view, asset playback with captions.
Final documentation pass: deployment guide, developer setup, tradeoffs,
future-work.
**Exit criteria**: a recruiter can clone, `docker compose up`, and use it.

## Deliberately out of scope

Custom model training · multi-region · event sourcing/Kafka · service mesh ·
multi-tenancy/orgs. Each is listed in `docs/` future-work with the reason —
knowing what *not* to build is part of the demonstration.
