# ADR-0003: Direct-to-storage uploads via presigned URLs

- Status: Accepted
- Date: 2026-07-09

## Context

Videos are large (hundreds of MB to GB). The naive design — client POSTs
multipart bytes to FastAPI, which writes them to storage — is how most tutorial
projects do it.

## Decision

The API never carries video bytes. Upload protocol:

1. `POST /v1/uploads` — client sends metadata (`filename`, `size_bytes`,
   `content_type`). API validates (size ceiling, content-type allowlist),
   creates a `videos` row with `status = pending_upload`, and returns a
   presigned **PUT** URL scoped to a server-generated object key
   (`raw/{video_id}/original.{ext}` — never a client-chosen path) with a short
   TTL and an enforced content-length range.
2. Client PUTs the file directly to MinIO/S3.
3. `POST /v1/videos/{id}/complete` — API HEADs the object to verify existence
   and size, flips the video to `uploaded`, creates the processing job, and
   enqueues the pipeline.

Downloads are symmetric: assets are served as presigned GET URLs, never proxied.

## Rationale

- **Throughput/memory**: proxying a 2 GB upload pins an API worker connection
  for minutes and makes API memory/network the ceiling on ingest. Object stores
  are built for exactly this load; the API stays a small metadata service.
- **Scaling honesty**: with direct upload, API replicas scale on request volume,
  not on bytes in flight — the whole premise of this architecture.
- **This is the production pattern** (YouTube, Mux, S3-backed products
  generally). Doing it correctly is a differentiator versus tutorial projects.

## Consequences

- **Trust boundary**: the client tells us when it finished, and can lie or
  vanish. Hence the server-side HEAD verification in step 3, and (Milestone 5)
  a sweep that expires `pending_upload` rows older than the URL TTL.
- **Local dev**: MinIO presigned URLs must be reachable from the host browser
  *and* from containers — the endpoint/hostname configuration (e.g. a single
  addressable hostname for MinIO) must be handled deliberately in Compose.
- Resumable/multipart uploads for very large files are out of scope initially;
  the protocol extends to S3 multipart later without API redesign.
- Malicious content is a real concern: workers must treat uploads as untrusted
  input (ffmpeg/ffprobe validation as the first pipeline step; failures mark the
  video `failed`, not crash the worker).
