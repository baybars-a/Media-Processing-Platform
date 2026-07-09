# ADR-0005: Synchronous SQLAlchemy and service layer (no async data path)

- Status: Accepted
- Date: 2026-07-09 (Milestone 2)

## Context

FastAPI supports async endpoints, and async SQLAlchemy + asyncpg is fashionable.
But Celery tasks are synchronous, and per ADR-0001 the API and workers share one
service/repository layer.

## Decision

Synchronous SQLAlchemy (psycopg 3) everywhere; API endpoints are plain `def`
functions, which FastAPI runs in a threadpool.

## Rationale

- An async data layer cannot be called from Celery tasks. We would either
  maintain two dialects of every service (async for API, sync for workers) or
  wrap sync code in threadpools anyway — both worse than uniform sync.
- Async pays off for high-fan-out I/O-bound servers (thousands of concurrent
  connections). This API is a low-QPS metadata service — video bytes never pass
  through it (ADR-0003). The threadpool model is more than sufficient, and
  boto3 (our storage SDK) is sync regardless.
- One mental model, one testing story, no `await`-forgotten footguns.

## Consequences

- If a genuinely async-shaped feature arrives (e.g. SSE job-status streaming),
  the *endpoint* can be async while calling sync services in a threadpool —
  an additive change.
- Interview answer, not apology: "async is a concurrency tool, not a default;
  our bottleneck is CPU in workers, not connections in the API."
