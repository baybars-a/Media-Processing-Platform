# Queue Design

> How work moves through the system. Companion to ADR-0002 (broker choice) and
> ADR-0004 (state/idempotency).

## Queues

| Queue | Tasks | Workload profile | Scaling signal |
|---|---|---|---|
| `media` | `probe`, `transcode`, `thumbnail`, `extract_audio` | CPU-bound (ffmpeg), minutes per task | queue depth × avg duration |
| `transcription` | `transcribe` | Very CPU/GPU-heavy (Whisper), memory-hungry | queue depth; the first queue to need dedicated hardware |
| `analysis` | `generate_captions`, `detect_highlights` | Light CPU, seconds per task | rarely the bottleneck |
| `default` | housekeeping (cleanup sweeps, deletions) | trivial | — |

One worker image serves any queue (`celery worker -Q <queue>`); the queue is a
deployment-time argument (ADR-0001). Routing is explicit via `task_routes` — a
task landing on `default` because someone forgot a route is a bug, and a test
asserts every task has an explicit route.

## Pipeline orchestration

> Revised in Milestone 2 — see ADR-0006. The original plan used Celery canvas;
> orchestration is now DB-driven: on task success, the job service computes
> which `PENDING` tasks have all dependencies `SUCCEEDED`, marks them `QUEUED`
> in the same transaction, and enqueues them after commit. Permanent failure
> cancels transitive dependents. No Celery result backend is used at all.

The DAG (defined in `services/pipeline.py`):

```
probe → transcode | thumbnail | extract_audio (parallel)
extract_audio → transcribe → generate_captions | detect_highlights (parallel)
```

- `probe` runs first and alone: it validates the upload with ffprobe (untrusted
  input, ADR-0003) and records duration/codec metadata. Everything downstream
  assumes a sane file.
- Tasks pass **IDs, not data**: a task receives `(job_id, task_row_id)` and
  reads inputs from storage/DB. Payloads through the broker stay tiny; the queue
  is never a data plane.

## Delivery semantics

- `task_acks_late = True`, `task_reject_on_worker_lost = True` →
  **at-least-once** delivery. The idempotency contract (ADR-0004) makes
  duplicates harmless.
- `worker_prefetch_multiplier = 1` — long tasks must not be hoarded by a busy
  worker while others idle.
- Redis `visibility_timeout` set comfortably above the longest expected task
  (transcode/transcribe of a long video), otherwise Redis re-delivers a task
  that is still legitimately running — a classic Celery/Redis footgun worth
  naming.
- Per-queue soft/hard time limits (e.g. soft 30 min on `media`,
  `transcription`; hard +5 min). Soft limit raises inside the task so it can
  mark its row `failed` cleanly before the hard kill.

## Retries

- Application errors: `autoretry_for` transient exception classes with
  exponential backoff + jitter, `max_retries = 3` (mirrored in
  `tasks.max_attempts`). Each retry transitions the row `running → queued` and
  increments `attempts`.
- **Permanent vs transient failures are distinguished in code**: a corrupt
  video (permanent) fails immediately to `failed` — retrying it three times
  wastes worker-minutes; a storage timeout (transient) retries.
- Retry exhaustion → task row `failed` with the error recorded → job `failed`.
  Milestone 5 adds a dead-letter queue: exhausted tasks' payloads are copied to
  a `dead_letter` queue/table for inspection and manual replay.

## Failure and recovery matrix

| Failure | Behaviour |
|---|---|
| Worker process crashes mid-task | Unacked message redelivered (acks_late); idempotent re-execution converges |
| Worker node dies | Same as above once visibility timeout lapses |
| Redis restarts (in-flight loss) | Reconciliation sweep (Milestone 5, on `default` queue) finds rows stuck in `queued`/`running` past a deadline via the `tasks(status, queued_at)` index and re-enqueues them — queue is lossy transport over a durable ledger (ADR-0002) |
| Poison message (task always crashes) | Retries exhaust → `failed` → DLQ; never blocks the queue for other jobs |
| Downstream of a failed task | Chain halts; unreached tasks stay `pending`; job is `failed` with the precise failing step visible in the API |

## Back-pressure (Milestone 5)

Ingest is naturally decoupled from processing — uploads land in object storage
regardless of worker health. Controls, in order of preference:

1. **Scale out** on queue depth (HPA in Milestone 7).
2. **Bound acceptance**: cap active jobs per user (cheap DB check at job
   creation) → `429`.
3. **Shed load last**: if queue depth × avg task duration exceeds an SLO
   threshold, new job creation returns `503 + Retry-After` while uploads still
   succeed.

## Observability hooks (consumed in Milestone 6)

Queue depth per queue (Redis `LLEN`), task duration histograms by
`task_name`, attempts distribution, DLQ size, worker heartbeats/utilization —
all made possible because every state transition is timestamped in PostgreSQL.
