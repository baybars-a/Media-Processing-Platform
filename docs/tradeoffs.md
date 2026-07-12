# Tradeoffs, Future Work, and What This Project Demonstrates

> The companion to the ADRs: what was deliberately NOT built, what broke and
> what fixing it taught, and how to talk about this project.

## Deliberate tradeoffs (the "why not X" list)

| Chose | Over | Because |
|---|---|---|
| One codebase, two images | Per-service repos | Services sharing a DB across a network boundary is a distributed monolith; the real boundary is API ↔ workers (ADR-0001) |
| Celery + Redis | RabbitMQ / SQS / Kafka | The broker is treated as lossy transport over a durable PostgreSQL ledger, so its delivery guarantees don't need to be perfect (ADR-0002); Kafka is a log, not a work queue |
| Sync SQLAlchemy | Async everything | Celery tasks are sync; one data-layer dialect shared by API and workers beats two (ADR-0005) |
| DB-driven DAG dispatch | Celery canvas | ~40 lines of pure, testable functions vs. nested chords over a result backend — and it powers the reconciliation sweep (ADR-0006) |
| Tasks table as the DLQ | Separate dead-letter table | A failed task row already has error/attempts/timestamps; replay is a new job, never a backdoor transition |
| Heuristic highlights | Trained model | Transparent, testable, swappable behind the processor contract; ML without a measured need is resume-driven development |
| Threads worker pool | Prefork + multiprocess metrics | Heavy work is ffmpeg subprocesses and GIL-releasing native code; prefork hid Prometheus counters for no workload benefit |
| Static-export frontend | SSR | The dashboard is a pure API client; a Node server would be operational surface with zero benefit |
| Cooperative cancellation | Preempting ffmpeg | Running work finishes but unblocks nothing; killing processes mid-write buys little and complicates the worker |

## Bugs found by running the system (not by tests)

Each of these became a permanent fixture (test, sweep, or design rule):

1. **Derived-status lost update** (M2): two workers finishing sibling tasks
   concurrently both wrote a stale job status. Fix: job-then-task lock
   ordering. The integration worker has run concurrently ever since.
2. **Root-owned model-cache volume** (M4): the non-root worker couldn't write
   Whisper's cache. Fix: the image pre-owns the mount point.
3. **Prefork hid worker metrics** (M6): counters lived in child processes the
   metrics server couldn't see. Fix: threads pool (right for this workload).
4. **Read-your-writes race** (M6): committing in FastAPI dependency teardown
   happens *after* the response is sent — register 201 then login 401. Fix:
   mutating routes commit before returning; teardown is rollback-only.
5. **Zombie job from pre-fix data** (M6): surfaced by the dashboard within
   minutes; healed by the new consistency-repair sweep, not a manual UPDATE.
6. **runAsNonRoot vs named users** (M7): the kubelet can't verify `USER app`;
   images pin numeric UID 10001.

## Future work (known, scoped, deliberately deferred)

- **Clip generation**: highlights.json already carries timestamps; an ffmpeg
  task cutting actual clips is one more processor behind the same contract.
- **ML highlight scoring** replacing heuristics — after measuring the
  heuristics' precision on real content, not before.
- **SSE job updates** (`GET /v1/jobs/{id}/events`) replacing polling.
- **Transactional outbox** if the reconciliation sweep's re-dispatch window
  ever proves too wide in practice.
- **S3 multipart/resumable uploads** for multi-GB files.
- **Refresh tokens**, rate limiting at the ingress, PodDisruptionBudgets.
- **Managed infra in prod**: RDS, S3, ElastiCache; secrets via ExternalSecrets.

## Resume bullets this project supports

- Designed and built a distributed video-processing platform (FastAPI, Celery,
  Redis, PostgreSQL, S3/MinIO, Docker, Kubernetes) that processes uploads
  through a 7-task DAG across independently scaled worker pools.
- Implemented fault-tolerant, idempotent at-least-once task execution with
  DB-backed state machines, bounded takeover of orphaned work, a
  reconciliation sweep for lost broker messages, and cooperative cancellation
  — verified by live kill-a-worker drills under Compose and Kubernetes.
- Integrated Whisper transcription, WebVTT captioning, and heuristic highlight
  detection behind a pure processor contract; bounded model memory with
  per-process singletons and queue-level concurrency limits.
- Instrumented the system with Prometheus (route-template HTTP metrics,
  scrape-time platform gauges, per-worker histograms), Grafana dashboards and
  alert rules as code; the dashboard surfaced and a self-healing sweep
  repaired a real data-consistency bug.
- Shipped CI (lint, strict typing, unit + integration suites against real
  Postgres/Redis/MinIO with a live Celery worker) and Kubernetes manifests
  with probes, HPA/KEDA autoscaling on queue depth, and zero-loss rolling
  deploys.

## Interview talking points (the two-question test)

- *Why is Kafka wrong here?* It's a partitioned log for event streams; a work
  queue needs per-message ack/retry for long-running heterogeneous tasks.
- *What happens when Redis loses an in-flight message?* Nothing is lost: the
  task row sits QUEUED/RUNNING in PostgreSQL past its deadline, the beat-
  scheduled sweep re-dispatches it, and delivery-side dedup/takeover makes the
  re-dispatch safe even if the original message survived.
