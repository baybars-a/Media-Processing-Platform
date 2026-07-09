# Database Schema

> PostgreSQL 16. Managed by Alembic migrations from Milestone 2 onward — the
> schema below is the design target; migrations are the source of truth.

## Entity-relationship diagram

```mermaid
erDiagram
    users ||--o{ videos : owns
    videos ||--o{ jobs : "processed by"
    jobs ||--o{ tasks : contains
    videos ||--o{ assets : produces
    tasks |o--o{ assets : "written by"

    users {
        uuid id PK
        citext email UK
        text password_hash
        timestamptz created_at
    }
    videos {
        uuid id PK
        uuid owner_id FK
        text original_filename
        text storage_key UK
        bigint size_bytes
        text content_type
        numeric duration_seconds "null until probed"
        video_status status
        timestamptz deleted_at "soft delete"
        timestamptz created_at
        timestamptz updated_at
    }
    jobs {
        uuid id PK
        uuid video_id FK
        smallint pipeline_version
        job_status status "derived, denormalized"
        timestamptz created_at
        timestamptz finished_at
    }
    tasks {
        uuid id PK
        uuid job_id FK
        task_name name
        task_status status
        smallint attempts
        smallint max_attempts
        text celery_task_id
        text error "last failure, truncated"
        timestamptz queued_at
        timestamptz started_at
        timestamptz finished_at
    }
    assets {
        uuid id PK
        uuid video_id FK
        uuid task_id FK "nullable"
        asset_kind kind
        text storage_key UK
        bigint size_bytes
        jsonb metadata "codec, resolution, language…"
        timestamptz created_at
    }
```

## Enums

| Enum | Values |
|---|---|
| `video_status` | `pending_upload`, `uploaded`, `processing`, `ready`, `failed` |
| `job_status` | `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `task_status` | `pending`, `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `task_name` | `probe`, `transcode`, `thumbnail`, `extract_audio`, `transcribe`, `generate_captions`, `detect_highlights` |
| `asset_kind` | `compressed_video`, `thumbnail`, `audio`, `transcript`, `captions`, `highlights` |

Postgres native enums, evolved via Alembic (`ALTER TYPE … ADD VALUE`). The
tradeoff versus `text + CHECK` is stricter guarantees for slightly more
migration ceremony — acceptable because these vocabularies change rarely.

## Design decisions

- **UUID PKs**: generated app-side, so objects can be keyed in storage
  (`raw/{video_id}/…`) *before* the DB row commits, and IDs leak no row-count
  information. Write locality of sequential ints is irrelevant at this scale.
- **`jobs.status` is denormalized on purpose.** Truth is derivable from `tasks`,
  but the API polls jobs constantly; recomputing per read is wasteful. Workers
  update job status in the *same transaction* as the task transition, which
  eliminates dual-write drift.
- **Task uniqueness**: `UNIQUE (job_id, name)` — the idempotency anchor
  (ADR-0004). A redelivered task upserts into the same row.
- **Transcripts live in object storage, not columns.** A `transcript` asset row
  points at JSON in storage. An hour of speech is ~50–100 KB of segments; the
  DB stores *pointers and state*, not documents. If full-text search over
  transcripts becomes a feature, add a projection table (or `tsvector`) then —
  driven by a real query need, not speculation.
- **Soft delete on videos** (`deleted_at`): storage cleanup is asynchronous (a
  deletion task), and hard-deleting rows while a worker holds the ID invites
  FK races. All user-facing queries filter `deleted_at IS NULL`.
- **`citext` for email** — case-insensitive uniqueness at the DB, not in app
  code that someone forgets once.

## Indexes (beyond PKs/uniques)

| Index | Serves |
|---|---|
| `videos (owner_id, created_at DESC) WHERE deleted_at IS NULL` | `GET /v1/videos` keyset pagination |
| `jobs (video_id, created_at DESC)` | job history per video |
| `tasks (job_id)` | job status aggregation |
| `tasks (status, queued_at)` | Milestone 5 reconciliation sweep ("stuck in `queued`/`running` since…") |
| `assets (video_id, kind)` | asset listing |

## Concurrency rules

- Every worker-side transition locks the **job row first, then the task row**
  (`SELECT … FOR UPDATE`); the state machine validates the transition inside
  those locks.
- The job lock is what makes the derived job status correct: without it, two
  sibling tasks completing concurrently each read the other's pre-commit
  status under `READ COMMITTED` and both write a stale job status (lost
  update — caught live by the Milestone 2 smoke test). Serializing on the job
  row means each recomputation sees the previous one's commit.
- Lock order is job → task *everywhere* because permanent failure mutates
  dependent task rows while holding the job lock; task-first ordering would
  deadlock against it.
- The task lock serializes duplicate deliveries of the same task
  (at-least-once, ADR-0002).
- Isolation stays at `READ COMMITTED`; correctness comes from ordered row
  locks and the state machine, not from elevated isolation levels.
