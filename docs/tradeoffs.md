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
| OpenTelemetry, context in message headers | Correlation id in task args | An id answers "which logs go together" but not "where did the time go"; headers keep telemetry out of the domain contract and out of rows the sweep re-dispatches from (ADR-0007) |
| Tracing sampled at 100% by default | 1-in-N sampling | The unit of interest is a job — rare, expensive, heavy-tailed. Sampling discards precisely the slow outliers a trace exists to explain |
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
7. **Unbounded connect blocked the whole API** (hardening pass): `pytest
   tests/unit` hung forever on a clean machine. The engine was built without
   `connect_timeout` and the Redis clients set only `socket_connect_timeout`,
   so neither bounded the case where a host accepts the route but never answers
   — a partition, as opposed to a refused connection. The blast radius was much
   larger than the test: every route is synchronous `def`, so all of them share
   Starlette's threadpool, and each `/readyz` probe (every 5s) or `/metrics`
   scrape (every 10s) against a partitioned dependency consumed one thread
   *permanently*. Roughly 40 probes — about three minutes — and the pod serves
   nothing at all, including `/healthz`, so liveness then restarts it: a
   dependency partition escalated into a crash loop. Fix: an explicit deadline
   on every outbound call, `SET LOCAL statement_timeout` for probe queries, and
   a unit suite with no network in its failure modes (it now runs in ~1.7s).
8. **Validation without reclamation** (hardening pass): nothing in the system
   ever called `delete_object`. A presigned PUT is not signed over content
   length, so a client could declare 1 KiB and upload 50 GiB; `complete`
   correctly rejected the mismatch and left the bytes in the bucket forever.
   The expiry sweep had the same shape — it soft-deleted the row and orphaned
   the object. Fix: reclaim on rejection, and reclaim in the sweep *before*
   marking the row, so a crash between the two retries instead of leaking.
9. **Authorization implemented three times** (hardening pass): videos checked
   owner *and* soft-deletion, jobs and assets checked owner only. Asset
   downloads therefore kept minting presigned URLs for videos their owner had
   deleted. Duplicated access rules don't drift in lockstep — they drift into
   holes. Fix: one implementation in `services/access.py`.

## Future work (known, scoped, deliberately deferred)

- **`DELETE /v1/videos/{id}`**: user-initiated deletion. The design follows the
  expiry sweep's ordering (reject while a job is active with 409, reclaim the
  raw object and every asset, then stamp `deleted_at`), and the read path is
  already correct — `services/access.py` treats a soft-deleted video as absent
  everywhere, including asset downloads. What is missing is the reclamation
  sweep for rows whose object deletion fails partway, which is what makes the
  endpoint safe to expose rather than merely present. Deferred rather than
  half-built: an endpoint that destroys user data is the wrong place to ship
  something only unit-tested.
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
