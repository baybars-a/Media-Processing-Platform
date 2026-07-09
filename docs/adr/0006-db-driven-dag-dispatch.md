# ADR-0006: DB-driven DAG dispatch instead of Celery canvas

- Status: Accepted (supersedes the canvas orchestration sketched in
  docs/queue-design.md at Milestone 1)
- Date: 2026-07-09 (Milestone 2)

## Context

The pipeline is a DAG (probe → {transcode, thumbnail, extract_audio};
extract_audio → transcribe → {captions, highlights}). Milestone 1 assumed
Celery canvas (chains/groups/chords) would express it.

## Decision

No canvas. The DAG lives in `services/pipeline.py` as a dependency map, and
dispatch is DB-driven:

1. Job creation inserts all task rows (`PENDING`) and queues the roots.
2. When a task **succeeds**, in the same transaction it computes which
   `PENDING` tasks now have all dependencies `SUCCEEDED`, marks them `QUEUED`,
   and — after commit — sends their messages.
3. When a task **fails permanently**, its transitive dependents are `CANCELLED`.

Ordering contract: state is committed first, messages sent second. A crash
between the two leaves rows `QUEUED` with no message — exactly what the
Milestone 5 reconciliation sweep re-enqueues. The worker tolerates the inverse
(message without a committed row) by ack-and-drop. A transactional outbox would
close this gap completely; it is deliberately deferred until the sweep proves
insufficient.

## Rationale

- Nested canvas (a group inside a chain inside a group) over a Redis result
  backend is a well-known flakiness source (chord unlock polling, lost
  callbacks). Our version is ~40 lines of pure, unit-testable functions.
- ADR-0004 already makes PostgreSQL the source of truth for task state; canvas
  would duplicate that state machine inside Celery where we can't query it.
- It removes the result backend entirely (`task_ignore_result=True`) — one
  less stateful dependency.
- The reconciliation sweep (M5) needs a "what should be running?" answer that
  only DB-driven dispatch can give; with canvas, mid-pipeline recovery means
  re-deriving canvas state, which Celery does not support.

## Consequences

- We own scheduling correctness: needs explicit tests (done — dispatch and
  cancellation are pure functions over task rows).
- The DAG is static per pipeline version; per-video dynamic DAGs would need
  dependency rows in the DB instead of a code map. YAGNI until then.
