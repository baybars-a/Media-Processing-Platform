# ADR-0001: One codebase, two deployables (not five microservices)

- Status: Accepted
- Date: 2026-07-09

## Context

The original sketch proposed separate services for the API gateway, a job
management service, and four worker services (video, speech-to-text, captions,
highlights). All of them would share one PostgreSQL database and be built by one
person.

## Decision

A single Python package (`backend/src/media_platform`) produces **two deployable
images**:

1. **API** — FastAPI application. Job management is a *service-layer module*
   inside it, behind an interface, not a network hop.
2. **Worker** — Celery worker. The four "worker services" become four **queues**
   (`media`, `transcription`, `analysis`, plus `default`); each queue gets its
   own deployment of the same image, scaled independently.

## Rationale

- Services that share a database are not microservices — they are a distributed
  monolith. Splitting API and job management across a network boundary adds
  latency, timeouts, retries, and partial-failure states while removing nothing.
- The boundary that *earns* separation is API ↔ workers: different scaling
  profiles (I/O-bound vs CPU-bound), different dependencies (the API image needs
  neither ffmpeg nor model weights), different failure domains (a worker OOM
  must not take down request serving).
- Independent scaling — the actual requirement behind "four worker services" —
  is delivered by per-queue deployments: `celery -Q transcription` pods scale on
  queue depth without touching `media` pods. Same demonstration of horizontal
  scaling, none of the code duplication.
- Four worker codebases means four copies of config, logging, DB models, and CI.
  For a solo project that is pure maintenance tax with no isolation benefit.

## Consequences

- Positive: one set of models/migrations, one CI pipeline, trivially consistent
  task contracts, honest microservice story to defend in interviews.
- Negative: worker and API code can grow entangled. Mitigation: enforce layering
  (API routers never import worker tasks' internals; workers touch the DB only
  through the shared repository/service layer) and review the seam each
  milestone.
- Extraction path if ever needed: the job service module has a narrow interface;
  promoting it (or a worker) to a real service is a packaging change, not a
  rewrite.
