# API Design

> All endpoints are versioned under `/v1`. JSON everywhere. OpenAPI is generated
> by FastAPI and is the canonical reference once code exists; this document is
> the design contract it must satisfy.

## Conventions

- **Auth**: `Authorization: Bearer <JWT>` on everything except `/v1/auth/*` and
  health endpoints. Short-lived access tokens (30 min); refresh tokens deferred
  until the frontend milestone.
- **IDs**: UUIDv4, generated server-side.
- **Errors**: consistent envelope, correct status codes.

  ```json
  { "error": { "code": "video_not_found", "message": "Video 3f2… does not exist" } }
  ```

  `400` validation, `401` unauthenticated, `403` not-your-resource, `404`
  missing, `409` invalid state transition (e.g. completing an already-completed
  upload), `422` semantic validation, `500` bug.
- **Ownership**: every video/job/asset read is scoped to the authenticated
  user. `403` (not `404`) for existing-but-foreign resources is deliberate — we
  are not hiding resource existence, and 403s are easier to debug.
- **Pagination**: `?limit=` (default 20, max 100) and `?cursor=` (opaque,
  keyset-based) on list endpoints. Offset pagination degrades on large tables;
  keyset is cheap to do from the start.

## Endpoints

### Auth

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/auth/register` | `{email, password}` → `201 {user}`. Argon2 hashing |
| POST | `/v1/auth/login` | `{email, password}` → `200 {access_token, token_type}` |
| GET | `/v1/auth/me` | Current user |

### Uploads and videos

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/uploads` | `{filename, size_bytes, content_type}` → `201 {video_id, upload_url, expires_at}`. Validates size ceiling and content-type allowlist. Presigned PUT per ADR-0003 |
| POST | `/v1/videos/{id}/complete` | Verifies object exists in storage; creates job; enqueues pipeline → `202 {job_id, status}` . `409` if not in `pending_upload` |
| GET | `/v1/videos` | List caller's videos (paginated, filter by `status`) |
| GET | `/v1/videos/{id}` | Video detail incl. latest job summary |
| DELETE | `/v1/videos/{id}` | Soft-delete video; cascades to assets asynchronously. `409` while a job is running |

### Jobs

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/jobs/{id}` | Job status with per-task breakdown — the polling endpoint |
| GET | `/v1/videos/{id}/jobs` | Job history for a video |
| POST | `/v1/videos/{id}/jobs` | Re-run the pipeline (reprocessing). `409` if one is already active |

`GET /v1/jobs/{id}` response shape:

```json
{
  "id": "…", "video_id": "…",
  "status": "running",
  "progress": { "total_tasks": 6, "succeeded": 3, "failed": 0 },
  "tasks": [
    { "name": "transcode",  "status": "succeeded", "attempts": 1,
      "queued_at": "…", "started_at": "…", "finished_at": "…", "error": null },
    { "name": "transcribe", "status": "running",   "attempts": 2, "…": "…" }
  ],
  "created_at": "…", "finished_at": null
}
```

Job `status` is derived: `queued` (no task started) → `running` → `succeeded`
(all terminal-success) / `failed` (any task terminally failed) / `cancelled`.

### Assets

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/videos/{id}/assets` | List assets (`kind`: `compressed_video`, `thumbnail`, `audio`, `transcript`, `captions`, `highlights`) |
| GET | `/v1/assets/{id}/download` | `200 {download_url, expires_at}` — presigned GET, never proxied |

### Operational (unversioned, unauthenticated)

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness: process is up. No dependency checks |
| GET | `/readyz` | Readiness: DB + Redis + storage reachable. K8s gates traffic on this |
| GET | `/metrics` | Prometheus exposition (Milestone 6) |

## Design notes

- **Polling now, SSE later**: `GET /v1/jobs/{id}` is cheap (one indexed query)
  and stateless. If UX needs push, add `GET /v1/jobs/{id}/events` as SSE — an
  additive change.
- **`202 Accepted`** for job creation is semantically correct for async work and
  worth defending in an interview: the request is accepted, not fulfilled.
- **No `PATCH /jobs`**: clients never mutate job state; only workers do. The
  only client verbs on jobs are create (re-run) and read. Cancellation
  (`POST /v1/jobs/{id}/cancel`) arrives with Milestone 5 since it requires
  worker cooperation to be truthful.
