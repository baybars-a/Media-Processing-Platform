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
  { "error": { "code": "not_found", "message": "video 3f2… does not exist" } }
  ```

  `401` unauthenticated, `403` not-your-resource, `404` missing, `409` invalid
  state transition (e.g. completing an already-completed upload), `422`
  validation — both schema-level and semantic — `429` rate-limited or over the
  active-job cap, `500` bug.

  This envelope is published to OpenAPI as `ErrorResponse` on every `/v1` route
  (`4XX`/`5XX`), and `api/errors.py` constructs responses from the same model,
  so the documented shape and the returned shape cannot drift. FastAPI's own
  request-validation failures are re-wrapped into it too — a client needs one
  parser, not two.

- **Rate limiting**: `POST /v1/auth/register` and `POST /v1/auth/login` are
  limited per client address (default 20/min, `AUTH_RATE_LIMIT_PER_MINUTE`).
  They are the only routes that are both unauthenticated and expensive —
  Argon2id is deliberately CPU-costly. Exceeding the limit returns `429` with
  `Retry-After`. The counter lives in Redis so the limit is shared across
  replicas rather than multiplied by them. Behind a proxy, set
  `TRUSTED_PROXY_COUNT`; otherwise `X-Forwarded-For` is ignored, because it is
  client-controlled and trusting it would let a caller mint a new identity per
  request.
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
| GET | `/v1/videos` | List caller's videos. Keyset-paginated (`limit`, `cursor`), optional `status` filter |
| GET | `/v1/videos/{id}` | Video detail incl. latest job summary |

`DELETE /v1/videos/{id}` is **not implemented** — see
[tradeoffs](tradeoffs.md#future-work-known-scoped-deliberately-deferred) for
the design and why it is deferred. Abandoned uploads are reclaimed
automatically by the expiry sweep, so storage does not grow without bound in
its absence; what is missing is user-initiated deletion.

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

Every dependency check on `/readyz` is bounded by an explicit client deadline
(`DATABASE_CONNECT_TIMEOUT_SECONDS`, `DATABASE_PROBE_TIMEOUT_MS`,
`REDIS_*_TIMEOUT_SECONDS`). This is load-bearing, not tidiness: all routes are
synchronous, so they share one bounded threadpool, and an unbounded probe
against a partitioned dependency consumes a thread permanently rather than
timing out. See [tradeoffs](tradeoffs.md#bugs-found-by-running-the-system-not-by-tests).

`/readyz` and `/metrics` are **not published through the Ingress**, which
routes an allowlist of public paths rather than `/`. `/readyz` enumerates which
dependencies are down, and the `platform_*` gauges publish business volume;
neither is something to hand to the internet. Prometheus scrapes the in-cluster
Service directly.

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
