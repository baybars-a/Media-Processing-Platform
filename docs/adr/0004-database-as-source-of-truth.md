# ADR-0004: PostgreSQL is the source of truth for job state; tasks are idempotent

- Status: Accepted
- Date: 2026-07-09

## Context

Celery offers a result backend that stores task states, and it is tempting to
answer `GET /v1/jobs/{id}` from it. Separately, `acks_late` redelivery
(ADR-0002) means any task may execute more than once.

## Decision

### 1. Job/task state lives in PostgreSQL, and only there

- Every pipeline run is a `jobs` row; every step is a `tasks` row with an
  explicit state machine:
  `PENDING → QUEUED → RUNNING → SUCCEEDED | FAILED | CANCELLED`, plus
  `RUNNING → QUEUED` on retry. Transitions are validated in one place in the
  service layer; illegal transitions raise.
- Workers transition their own task rows (with timestamps and attempt counts)
  as they execute. Job status is **derived** from task states, not stored
  independently — no dual-write drift between "job says done, tasks say
  running".
- Celery's result backend is an implementation detail for canvas coordination
  (chords need one); it is never read by the API.

Why: the result backend is transient (Redis), has TTLs, and disappears on
broker loss — exactly when users most need to know what happened. It also can't
answer relational questions ("all failed transcription tasks this week").
A database the API already owns can.

### 2. Every task is idempotent — a hard contract

With `acks_late`, redelivery after a worker crash is *expected* behaviour, not
an edge case. Rules for every task, enforced in review and tested explicitly:

- **Deterministic output keys**: a task writes to
  `assets/{video_id}/{kind}/...` derived from its inputs — re-running overwrites
  the same object rather than duplicating it.
- **Upsert, don't insert**: DB writes are keyed on `(job_id, task_name)` /
  natural keys, so a second execution converges to the same row.
- **Check-then-skip fast path**: a task that finds its own `SUCCEEDED` state or
  existing output may return immediately.
- **No non-idempotent side effects** (emails, external notifications) inside
  processing tasks; those belong in dedicated tasks designed for at-least-once
  delivery.

## Consequences

- Workers need DB access — accepted and bounded by the shared repository layer
  (ADR-0001).
- Slightly more bookkeeping per task (state writes), repaid in full by
  debuggability, user-facing accuracy, and the Milestone 5 reconciliation sweep
  which *requires* durable task state to exist.
- The `tasks` table doubles as an audit log: attempts, durations, and errors
  per step — which is most of what Milestone 6's metrics need.
