# ADR-0002: Celery with Redis broker as the task queue

- Status: Accepted
- Date: 2026-07-09

## Context

The system's core is asynchronous background processing of video pipelines with
retries, routing to heterogeneous workers, and multi-step orchestration
(transcript → captions/highlights). We need a broker and a task framework.

## Options considered

| Option | Verdict | Why |
|---|---|---|
| **Celery + Redis** | **Chosen** | Mature retries/routing/rate limits; canvas (chain/group/chord) models our DAG natively; Redis is one lightweight container and doubles as a cache later |
| Celery + RabbitMQ | Rejected for now | Strictly better delivery guarantees (publisher confirms, durable queues, native dead-lettering) but a second stateful service to operate and learn. Our mitigation for Redis's weaker guarantees is architectural (see below), so RabbitMQ's edge doesn't buy enough yet. Documented as the upgrade path |
| AWS SQS | Rejected | Couples local development to AWS or to LocalStack emulation; no fan-out/chord primitives — we would hand-roll orchestration |
| Kafka | Rejected | A distributed log for event streaming, not a work queue. No per-message ack/retry semantics for long-running tasks. Using it here signals resume-driven development |
| Dramatiq / arq | Rejected | Cleaner cores than Celery, but weaker orchestration primitives and far smaller operational ecosystem (monitoring, docs, interview recognition) |

## Decision

Celery 5 with Redis as broker. Configuration principles fixed now, implemented
in Milestone 2:

- `task_acks_late = True` + `task_reject_on_worker_lost = True` — a task is
  acknowledged only after completion, so a crashed worker's task is redelivered.
- Therefore **every task must be idempotent** (see ADR-0004). This is a hard
  contract, enforced in code review and tests.
- `worker_prefetch_multiplier = 1` for long-running video tasks — prefetching
  ten 2-hour transcode jobs into one worker starves the fleet.
- Celery's result backend is **not** used for user-facing status (ADR-0004).
- Named queues (`media`, `transcription`, `analysis`) with explicit
  `task_routes`; no task runs on an implicit default queue.

## Known weakness and mitigation

Redis as a broker can lose in-flight messages on hard failure (it is not a
durable, confirmed-delivery broker). Mitigation is architectural, not
configurational: PostgreSQL holds every task's state, so a periodic
reconciliation sweep (Milestone 5) finds tasks stuck in `QUEUED`/`RUNNING`
beyond a deadline and re-enqueues them. The queue is treated as **lossy
transport over a durable ledger** — a pattern worth being able to explain in an
interview.

## Consequences

- Dead-letter behaviour must be built explicitly (a `FAILED` terminal state plus
  a dead-letter queue in Milestone 5); Redis gives us none for free.
- If delivery guarantees ever become contractual, swap the broker to RabbitMQ —
  Celery makes that a config change plus a re-validation of ack semantics, not a
  rewrite.
