# Engineering Backlog

> Staff-engineer review of the whole repository, run 2026-08-08 against the
> working tree (44 modified + 19 untracked files on top of `49b4b04`).
> Implementation happens one item at a time.
>
> **Read this first.** This codebase is already well above student level. The
> module boundaries are right, the concurrency reasoning is real, the comments
> explain *why* rather than *what*, and several findings below are things the
> author already identified and deliberately deferred. The backlog is therefore
> not a list of things done badly — it is the gap between "very strong portfolio
> project" and "code I would not flag in review at a company that pays for
> correctness." Where an item is a judgement call rather than a defect, it says so.
>
> Difficulty: **S** ≈ under an hour · **M** ≈ half a day · **L** ≈ a day or more.

---

## Part 1 — Prioritised backlog

### Critical

Defects that produce wrong behaviour, data corruption, or a security hole in
normal operation.

---

#### C1 — Concurrent job creation bypasses both the one-active-job rule and the per-user cap

- **Description:** [`JobService.create_job_for_video`](../backend/src/media_platform/services/job_service.py#L61-L95) checks
  "is a job already active for this video?" and "is the user under
  `max_active_jobs_per_user`?" with two `SELECT`s, then `INSERT`s — with no lock
  on the video row and no database constraint behind either rule. Under READ
  COMMITTED, two concurrent `POST /v1/videos/{id}/jobs` (double-click, retry,
  two browser tabs) both see zero active jobs and both commit.
- **Impact:** Two full 7-task DAGs run for one video. They race on identical
  deterministic storage keys, so the loser hits the `assets.storage_key` unique
  constraint, `_upsert_asset` raises `IntegrityError`, and the runner's
  `except Exception` marks the task **permanently failed** and cancels its
  dependents. The user sees a spuriously failed job, doubled worker-minutes, and
  doubled egress. The per-user cap — the system's only admission control — is
  bypassed the same way, so the back-pressure story has a hole in exactly the
  concurrency it exists to bound.
- **Why professionals care:** Read-then-write over an unlocked row is not a
  race that "rarely happens" — it is the default outcome under concurrency, and
  it is the exact class of bug this project already fixed once (the derived-status
  lost update). An invariant enforced only in application code is a comment, not
  a constraint. Cross-request invariants belong in the schema, where no future
  code path can forget them.
- **Proposed solution:** Two layers. (1) A partial unique index —
  `CREATE UNIQUE INDEX uq_jobs_one_active_per_video ON jobs (video_id) WHERE
  status IN ('queued','running')` — making a second active job impossible to
  commit; catch the `IntegrityError` and translate it to the existing
  `InvalidStateError` (409), so the API contract is unchanged. (2) Take
  `SELECT ... FOR UPDATE` on the **video** row at the top of
  `create_job_for_video`, which serialises the cap check per owner and, being a
  video-then-job-then-task order, extends the existing lock hierarchy rather than
  competing with it. Document the extended order in `docs/database-schema.md`.
  The per-user cap remains advisory across *different* videos of the same owner
  — acceptable and worth stating, since the hard constraint now covers the
  duplicate-processing case that actually costs money.
- **Difficulty:** M (new migration, constraint-violation mapping, integration
  test firing two concurrent requests).
- **Dependencies:** none. Do this before H10, which touches the same migration surface.

---

#### C2 — The object-storage client has no timeouts, contradicting the project's own deadline rule

> **Resolved** in `71da9de`. Shipped values differ from the proposal below:
> connect 3.0s, read 60.0s, and `object_storage_max_retries` = 2 (retries, not
> total attempts — botocore's `max_attempts` key resolves to
> `total_max_attempts = value + 1`). The read deadline was set looser than the
> proposed 30s because the same client streams multi-gigabyte transcode media;
> the separate tighter-timeout client for `ping()`/`head()` was **not** built,
> so a readiness probe still inherits the 60s read deadline. That remains open.

- **Description:** [`object_storage._client`](../backend/src/media_platform/storage/object_storage.py#L34-L43) builds
  botocore `Config` with only `signature_version` and `addressing_style`. There
  is no `connect_timeout`, no `read_timeout`, and no `retries` cap. Meanwhile
  `core/config.py` carries a 9-line essay explaining that every outbound call
  must have a deadline because all routes are sync `def` and share Starlette's
  bounded threadpool.
- **Impact:** `storage.head()` runs on the `POST /v1/videos/{id}/complete`
  request path and `storage.ping()` runs on every `/readyz` probe (5s period).
  botocore's defaults are a 60s connect timeout and a 60s read timeout with 5
  retry attempts — up to ~10 minutes of blocking per call against a
  blackholing S3/MinIO endpoint. Each such call holds one threadpool thread for
  that whole window. This is a slower-motion replay of bug #7 in
  `docs/tradeoffs.md`, which the team already diagnosed as escalating a
  dependency partition into a crash loop.
- **Why professionals care:** The rule was already derived, written down, and
  paid for in an outage. Applying it to Postgres and Redis but not to the third
  network dependency is not a different decision — it is an omission, and it is
  the kind reviewers notice because the reasoning is right there in the file
  next door.
- **Proposed solution:** Add `object_storage_connect_timeout_seconds` (default
  5), `object_storage_read_timeout_seconds` (default 30 — uploads legitimately
  take longer than a probe), and `object_storage_max_attempts` (default 3) to
  `Settings`; pass them via `Config(connect_timeout=…, read_timeout=…,
  retries={"max_attempts": …, "mode": "standard"})`. Consider a separate,
  tighter-timeout client for `ping()`/`head()` versus the worker's bulk
  transfers, since a 30s read timeout is wrong for a 5s-period readiness probe.
  Extend `tests/unit/test_connection_bounds.py` — the file that exists for
  exactly this class of regression — to assert the S3 client's config.
- **Difficulty:** S.
- **Dependencies:** none.

---

#### C3 — Production-unsafe defaults boot silently; `environment` is an unvalidated free string

- **Description:** `Settings.object_storage_secret_key` defaults to
  `"minioadmin"`, `object_storage_access_key` to `"minioadmin"`, and
  `environment` is `str = "dev"` with `# dev | test | prod` as a *comment*
  rather than a type. Only `jwt_secret` is mandatory. Nothing checks that a
  process claiming `ENVIRONMENT=prod` is not running on the local MinIO
  credentials, and `ENVIRONMENT=production` (or `Prod`, or a typo) is accepted
  and silently means nothing — `deployment.environment` in the trace resource
  and any future environment branch would take it at face value.
- **Impact:** A deployment that forgets one env var comes up healthy, passes
  `/readyz`, and serves traffic against the wrong bucket with well-known
  credentials. The failure is silent, which is the worst property a
  misconfiguration can have.
- **Why professionals care:** "Fail to boot" is the correct response to
  missing production configuration; "boot with a default that happens to be a
  published credential" is how buckets end up on the news. A free-string
  environment field is also a type that should have been an enum on the day it
  was written — it costs one line and removes a whole class of typo.
- **Proposed solution:** Make `environment` a `Literal["dev","test","prod"]`
  (or `StrEnum`), and add a `@model_validator(mode="after")` that, when
  `environment == "prod"`, rejects: default storage credentials, a `jwt_secret`
  matching any committed dev value, `object_storage_create_bucket=True`, and
  `cors_allow_origins` containing a localhost origin. Unit-test each rejection —
  they are pure-function assertions with no infrastructure.
- **Difficulty:** S.
- **Dependencies:** cheapest done together with M1 (Settings restructuring), but
  independent.

---

### High

Real defects or significant gaps that a reviewer would raise, but which do not
corrupt data in normal operation.

---

#### H1 — `verify_password` lets a malformed hash escape as a 500

- **Description:** [`security.verify_password`](../backend/src/media_platform/core/security.py#L25-L29) catches
  `argon2.exceptions.VerificationError`. Verified against the pinned
  argon2-cffi: `InvalidHashError.__mro__` is
  `(InvalidHashError, ValueError, Exception, …)` — it is **not** a subclass of
  `VerificationError`, and it is what the library raises for an empty,
  truncated, or non-argon2 hash string. Those inputs propagate uncaught.
- **Impact:** A `users.password_hash` value that is not a well-formed argon2
  hash turns a login attempt into an unhandled exception → HTTP 500 instead of
  401. Not reachable through normal operation (every hash is written by
  `hash_password`, and the 97-char output fits `String(255)` comfortably), so
  this is robustness rather than a live bug: it becomes reachable through a
  partial restore, a bad backfill, or the day someone migrates hashing schemes.
  It also gives an attacker a distinguishable response for such accounts.
- **Why professionals care:** An authentication primitive should have exactly
  two outcomes. Catching a sibling exception class rather than the right one is
  the sort of thing that is invisible until the migration that makes it fire.
- **Proposed solution:** Catch `(VerificationError, InvalidHashError)` — or,
  more robustly, `except Exception` with a `logger.error("corrupt_password_hash",
  user_id=…)` — and return `False`. Add unit cases for empty string, garbage,
  and a truncated hash. While in the file, add `check_needs_rehash` on
  successful verification so Argon2 parameter upgrades migrate users on login
  instead of never.
- **Difficulty:** S.
- **Dependencies:** none.

---

#### H2 — The Prometheus collector runs four unbounded aggregate scans on every scrape

- **Description:** [`PlatformCollector._ledger_counts`](../backend/src/media_platform/api/metrics.py#L101-L154)
  issues `SELECT status, count(*) … GROUP BY status` against `tasks`, `jobs`,
  and `videos`, plus a joined stuck-task count — on every scrape, on every API
  replica. None of these tables has an index that serves a full grouped count;
  Postgres will seq-scan.
- **Impact:** Cost grows linearly with total rows ever created and multiplies
  by scrape interval × replica count. At 15s scrapes and 6 HPA replicas that is
  24 full scans of `tasks` per minute forever. The `SET LOCAL statement_timeout`
  bounds the damage to the *API* — the query is killed at 2s — but it does not
  bound the damage to the *database*, and once the timeout starts firing the
  gauges go blank precisely when volume is high enough to need them.
- **Why professionals care:** "The monitoring query is the thing that takes the
  database down" is a genuine production classic. The mitigation here is also
  self-defeating: a metric that disappears under load is worse than absent,
  because dashboards and the `MetricsScrapeDegraded` alert both go quiet.
- **Proposed solution:** In order of preference: (a) have exactly one replica
  compute these — move the platform gauges to a beat-scheduled task writing to a
  small summary table, or gate the collector behind a Redis lease so only one
  API pod runs it per interval; (b) restrict the counts to non-terminal rows
  (`WHERE status IN ('pending','queued','running')`, which is the only part
  anyone alerts on) backed by a partial index, and expose lifetime totals as
  worker-side counters instead of scrape-time gauges — counters are what
  Prometheus wants for monotonic quantities anyway. Add a `test_query_efficiency`
  case asserting the scrape's statement count and shape.
- **Difficulty:** M.
- **Dependencies:** interacts with H6 (the alert built on these gauges).

---

#### H3 — Milestone numbers are scattered through production source

- **Description:** 11 source files carry comments like "Milestone 5
  reconciliation sweep", "the seam Milestone 4 slots Whisper into", "consumed by
  Kubernetes probes in Milestone 7", "Designed for exactly this in Milestone 2".
  `services/pipeline.py`'s module docstring still says *"Milestone 2 note: task
  bodies are placeholders"* — which has been false since Milestone 4.
- **Impact:** No runtime effect. Substantial signal effect: this is the single
  loudest "university project" tell in the repository. A reader outside the
  project cannot resolve "Milestone 5" to anything, and a stale claim in a module
  docstring is worse than no docstring — it actively misleads.
- **Why professionals care:** Comments are read by people without the
  project-history context, and they must survive the schedule that produced
  them. Referring to internal delivery phases in shipped code is the same
  mistake as a comment referring to a Jira ticket nobody can open. The *content*
  of these comments is excellent — only the framing is wrong.
- **Proposed solution:** Rewrite each to state the reason without the schedule:
  "Serves the reconciliation sweep (`MaintenanceService.reconcile_stuck_tasks`)"
  instead of "Serves the Milestone 5 reconciliation sweep". Delete the false
  placeholder claim in `pipeline.py`. Keep milestone framing where it is
  genuinely historical narrative and clearly labelled as such — `docs/roadmap.md`
  and the bug list in `docs/tradeoffs.md` are the right homes for it.
- **Difficulty:** S (mechanical, ~30 comment edits, zero behaviour change).
- **Dependencies:** none. High value per unit of risk — a strong early item.

---

#### H4 — `wait_for_schema.py` is Python source living inside a ConfigMap string

- **Description:** [`config.yaml`](../infrastructure/kubernetes/config.yaml#L38-L54) embeds a
  17-line Python program as a YAML block scalar, mounted into every application
  pod's initContainer. It is not linted by ruff, not type-checked by mypy, not
  covered by any test, and not visible to `scripts/check_manifests.py`.
- **Impact:** Every application pod in the cluster gates its startup on code
  that no quality gate in this repository can see. A syntax error ships; the
  failure surfaces as `CrashLoopBackOff` on an initContainer at deploy time. The
  program also swallows every exception into a print and retries — including a
  bad `DATABASE_URL`, which will loop for 240 seconds before failing.
- **Why professionals care:** Code in configuration is code that has escaped
  the pipeline. The whole point of the CI this project already has is that
  nothing reaches a cluster unchecked; an inline script is a hole in that.
- **Proposed solution:** Move it to `backend/src/media_platform/db/wait_for_schema.py`
  as a proper module with a `main()` entry point, so it is linted, typed, and
  unit-testable (inject the engine; assert the retry/exit behaviour). Both
  images already contain the package, so the initContainer becomes
  `command: ["python", "-m", "media_platform.db.wait_for_schema"]` and the
  ConfigMap key, the `platform-scripts` volume, and its four mounts all
  disappear — a net simplification of five manifests. Distinguish
  "schema not ready yet" (retry) from "cannot connect / bad URL" (fail fast).
- **Difficulty:** M.
- **Dependencies:** none.

---

#### H5 — The probe stage's metadata is discarded, so two later stages re-run ffprobe

- **Description:** [`ffmpeg.parse_probe_output`](../backend/src/media_platform/worker/processors/ffmpeg.py#L79-L111)
  extracts duration, codecs, dimensions, container, and `has_audio`. `probe`
  returns only `video_duration_seconds`; everything else is logged and dropped.
  Consequently `thumbnail` re-runs `probe_cmd` to find a seek offset and
  `extract_audio` re-runs it to test `has_audio` — each downloading the source
  video and shelling out to ffprobe again.
- **Impact:** Three ffprobe executions per job instead of one, and — worse —
  the raw video is downloaded by `raw_file()` in each of the four media stages.
  On the benchmark's 14.5 MiB files that is invisible; on the multi-GB files
  `max_upload_bytes` permits (5 GiB) it is gigabytes of redundant egress and
  disk per job. It is also a correctness smell: two stages independently
  re-derive facts the DAG already established, so they can disagree.
- **Why professionals care:** A DAG whose stages recompute their predecessors'
  results is not really a DAG. Persisting probe output also unlocks obvious
  product surface — resolution and codec on the video detail page, "no audio
  track" as a first-class state — for nothing extra.
- **Proposed solution:** Have `probe` emit its full metadata dict, and persist
  it: either a `Video.probe_metadata` JSONB column (simplest, one migration,
  queryable) or a `PROBE_METADATA` asset (consistent with the existing
  asset-per-output model, no schema change). Extend `ProcessorInput` with a
  lazy `video_metadata()` accessor so `thumbnail` and `extract_audio` read it
  instead of re-probing. Note the honest tradeoff: this does **not** eliminate
  the repeated raw-video downloads, which are inherent to running stages on
  different pods — say so in the docs rather than implying it does.
- **Difficulty:** M.
- **Dependencies:** shares a migration with C1/H10 if a column is chosen.

---

#### H6 — `DeadLettersGrowing` applies `increase()` to a gauge

- **Description:** [`alerts.yml`](../infrastructure/prometheus/alerts.yml#L12-L16) evaluates
  `increase(platform_tasks{status="failed"}[15m]) > 3`. `platform_tasks` is a
  `GaugeMetricFamily` — a point-in-time row count from the ledger.
- **Impact:** `increase()` assumes counter semantics: it extrapolates over the
  window and treats any decrease as a counter reset. Against a gauge it produces
  numbers with no defined meaning — it will miss real failure bursts (a rise and
  fall inside the window can net to zero) and can fire on nothing (extrapolation
  at range edges). The dead-letter alert, which guards the project's headline
  reliability story, is therefore not trustworthy.
- **Why professionals care:** Counter-versus-gauge is the first thing anyone
  who has operated Prometheus checks, and an alert that lies is worse than a
  missing one because it trains people to ignore the channel.
- **Proposed solution:** Alert on the real counter that already exists —
  `increase(pipeline_task_executions_total{outcome="failed"}[15m]) > 3` — which
  is monotonic, worker-side, and semantically correct. Keep the gauge for
  "how many failed tasks are sitting in the DLQ right now" as a separate
  threshold alert. While in the file, add `runbook_url` annotations (H12 covers
  the runbooks) and reconsider `ScrapeTargetDown`'s bare `up == 0`, which will
  fire for every target in the file including dev-only ones.
- **Difficulty:** S.
- **Dependencies:** H2 may change what the gauges cover.

---

#### H7 — The API has no graceful-shutdown handling, so rolling deploys drop requests

- **Description:** [`api.yaml`](../infrastructure/kubernetes/api.yaml) has no `preStop` hook, no
  explicit `terminationGracePeriodSeconds`, and uvicorn is started with no
  `--timeout-graceful-shutdown`. The worker Deployments got this right
  (45s grace, documented warm shutdown); the API did not.
- **Impact:** On pod deletion, Kubernetes removes the pod from Service
  endpoints and sends SIGTERM concurrently — endpoint propagation to kube-proxy
  and the ingress is asynchronous and typically lags by hundreds of milliseconds
  to seconds. uvicorn begins refusing connections immediately, so in-flight and
  newly-routed requests fail. Every rolling deploy and every HPA scale-down
  produces a burst of 502s. [`docs/kubernetes.md`](kubernetes.md) documents the
  graceful SIGTERM path for the workers and describes rolling deploys as the
  graceful path generally; that is accurate for the workers and does not hold
  for the API.
- **Why professionals care:** This is the single most common Kubernetes
  availability bug, and it is invisible in any test that does not deploy under
  load. Its absence next to a correctly configured worker Deployment reads as
  copy-paste rather than design.
- **Proposed solution:** Add `terminationGracePeriodSeconds: 30` and a
  `preStop` `exec` sleeping ~5s, so endpoint removal wins the race before
  SIGTERM does any harm; pass `--timeout-graceful-shutdown 20` to uvicorn.
  Verify with a `kubectl rollout restart` under a load generator and record the
  measured error count in `docs/kubernetes.md` — an unverified claim is the
  thing being fixed.
- **Difficulty:** S to implement, M to verify honestly.
- **Dependencies:** none.

---

#### H8 — No check that migrations match the models, despite the README claiming one

- **Description:** The repository has exactly one migration
  (`8affc0f76be2_initial_schema`). The integration suite runs `alembic upgrade
  head`, which proves migrations *execute*; nothing proves they produce the
  schema the ORM expects. `README.md` lists "Automated database migration
  verification" under Quality.
- **Impact:** Any model change that needs DDL — and C1, H5, and H10 all do —
  can be written, pass every gate, and fail at runtime in a real deployment
  where the schema comes from migrations rather than `create_all`. The unit
  suite cannot catch it because it builds SQLite from metadata directly.
- **Why professionals care:** Model/migration drift is the standard way an ORM
  project breaks production, and it is trivially preventable. The overstated
  README claim is separately worth fixing: claims are the currency of a
  portfolio, and one that does not survive inspection costs more than it earns.
- **Proposed solution:** Add an integration test that runs
  `alembic.autogenerate.compare_metadata` against the upgraded database and
  asserts the diff is empty; wire it into the `integration-tests` CI job. Also
  add a test that `downgrade` runs cleanly, since the initial migration's manual
  enum cleanup is exactly the kind of hand-edit that rots. Then either make the
  README's wording match what is checked, or leave it once the check is real.
- **Difficulty:** S.
- **Dependencies:** do this **before** C1/H5/H10 so their migrations are covered
  the moment they land.

---

#### H9 — Database-level integrity is thin: no cascades, no checks, no server defaults

- **Description:** Every foreign key in
  [`8affc0f76be2`](../backend/src/media_platform/db/migrations/versions/8affc0f76be2_initial_schema.py)
  is declared without `ondelete`. `Job.tasks` has `cascade="all, delete-orphan"`
  at the ORM level only. There are no `CHECK` constraints (`attempts >= 0`,
  `max_attempts > 0`, `size_bytes > 0`, `duration_seconds > 0`). All timestamps
  default in Python (`default=utcnow`) with no `server_default`, and
  `assets.metadata` is `NOT NULL` with no server-side default.
- **Impact:** Any deletion path that is not the ORM — a migration, a support
  query, a future `DELETE /v1/videos/{id}` (already designed in
  `docs/tradeoffs.md`) — either fails on a constraint or orphans rows. Any
  insert that is not the ORM violates NOT NULL on `metadata` or writes a NULL
  timestamp. Nothing in the database prevents `attempts = -1`.
- **Why professionals care:** The database is the last line of defence and the
  only one that outlives the application. A schema that is only correct when
  accessed through today's ORM code is not a schema, it is a convention.
- **Proposed solution:** One migration adding: `ondelete="CASCADE"` on
  `tasks.job_id`, `jobs.video_id`, and `assets.video_id`; `ondelete="SET NULL"`
  on `assets.task_id` (an asset outliving its producing task is legitimate);
  `CHECK` constraints for the four bounds above; `server_default=func.now()` on
  `created_at`/`updated_at`; `server_default='{}'` on `assets.metadata`. Mirror
  every one in the model definitions so the drift check (H8) stays green.
- **Difficulty:** M.
- **Dependencies:** H8 first. Combine into one migration with C1 and H5 if their
  timing lines up.

---

#### H10 — The engine has no pool configuration

- **Description:** [`get_engine`](../backend/src/media_platform/db/session.py#L34-L43) passes
  `pool_pre_ping` and `connect_args` and nothing else — so `pool_size=5`,
  `max_overflow=10`, `pool_timeout=30`, `pool_recycle=-1` (SQLAlchemy defaults).
- **Impact:** Up to 15 connections per process. With 6 API replicas plus 3
  worker pools plus beat, that is a ceiling well past a default Postgres
  `max_connections=100` before anything else connects — and the failure mode is
  `FATAL: sorry, too many clients`, which looks like a database outage. The 30s
  `pool_timeout` also means a checkout under exhaustion blocks a threadpool
  thread for 30s, re-creating the threadpool-exhaustion shape that bug #7 was
  about. `pool_recycle=-1` means connections are never proactively rotated, so a
  cloud load balancer's idle-connection reaping surfaces as random query errors.
- **Why professionals care:** Connection budget is a capacity decision that has
  to be made once, deliberately, and written down — most teams discover theirs
  during an incident.
- **Proposed solution:** Add `pool_size`, `max_overflow`, `pool_timeout`, and
  `pool_recycle` to `Settings` with defaults sized against replica count
  (e.g. 5/5/5/1800), pass them to `create_engine`, and document the arithmetic
  (replicas × (pool_size + max_overflow) ≤ Postgres `max_connections` − headroom)
  in `docs/database-schema.md`. Extend `test_connection_bounds.py`. Note this
  differs per process type — a threads worker at concurrency 2 wants a much
  smaller pool than an API replica — so consider deriving it rather than sharing
  one number.
- **Difficulty:** S to set, M to size honestly.
- **Dependencies:** none.

---

#### H11 — No NetworkPolicy anywhere in the cluster

- **Description:** The manifests achieve Pod Security Standards *restricted*
  and enforce it in CI, but the namespace has no `NetworkPolicy`. Every pod can
  reach Postgres, Redis, and MinIO, and the API's `/metrics` and `/readyz` are
  reachable from any pod in the cluster.
- **Impact:** A single compromised or misbehaving workload has unrestricted
  lateral reach to the datastores. Defence in depth stops at the pod boundary.
- **Why professionals care:** PSS restricted and NetworkPolicy are the two
  halves of a Kubernetes security posture; shipping one and not the other is a
  visible asymmetry, and it is the first thing a security-minded interviewer
  will ask about given how carefully the rest is done.
- **Proposed solution:** A default-deny ingress policy for the namespace plus
  explicit allows: ingress-controller → api:8000, prometheus → api:8000 and
  worker:9100, api/worker/beat → postgres:5432, redis:6379, minio:9000, and DNS
  egress for all. Extend `scripts/check_manifests.py` to assert that every
  application workload is covered by at least one policy — the same
  enforce-in-CI treatment the pod security context already gets. Verify on kind
  (Calico or Cilium; note that kind's default CNI ignores NetworkPolicy, which
  must be stated or the verification is theatre).
- **Difficulty:** M.
- **Dependencies:** none.

---

#### H12 — The frontend swallows errors silently and has an unhandled rejection

- **Description:** [`VideoDetail`](../frontend/components/VideoDetail.tsx#L89) calls
  `api.cancelJob(...).catch(() => undefined)` and
  `api.rerun(...).catch(() => undefined)`. The playback effect
  ([L55-L61](../frontend/components/VideoDetail.tsx#L55-L61)) runs an async IIFE with
  no `.catch`. Separately, the polling comment claims *"Poll while anything is
  active; settle down once terminal"* while the `setInterval` is unconditional
  and never settles.
- **Impact:** A 409 (job already active) or 429 (over the cap) on re-run
  produces a UI that does nothing at all — the user clicks and gets silence,
  which is the worst possible feedback. A failure resolving a presigned URL
  becomes an unhandled promise rejection in the console. And every open video
  detail polls three endpoints every 2 seconds forever, including after the job
  reached a terminal state and even when the tab is hidden.
- **Why professionals care:** Empty catch blocks are on every code-review
  checklist ever written, and a comment that contradicts the code beneath it is
  worse than no comment. This matters disproportionately here because the
  dashboard is the first thing a recruiter opens.
- **Proposed solution:** Route both mutations through the existing `error`
  state and render `ApiError.message`; add `.catch(setError)` to the playback
  effect. Make the polling actually conditional on a non-terminal job status, as
  the comment promises, and pause on `document.visibilityState === "hidden"`.
- **Difficulty:** S.
- **Dependencies:** none.

---

### Medium

Improvements a reviewer would request but not block on; consistency,
maintainability, and hygiene.

---

#### M1 — `Settings` is a 40-field god-object

`Settings` mixes app identity, tracing, database, Redis, storage, JWT, Celery,
ffmpeg, Whisper, back-pressure, rate limiting, reconciliation, and CORS in one
flat namespace. **Impact:** every module that needs one value imports the whole
surface; no grouping tells a reader which knobs move together; `get_settings()`
is called from deep inside services, hiding the dependency.
**Why professionals care:** configuration is an interface, and a flat one
provides no affordances. **Solution:** nested `BaseModel` groups
(`DatabaseSettings`, `StorageSettings`, `TracingSettings`, …) composed into
`Settings` with `env_nested_delimiter="__"`, **keeping the existing flat env-var
names working** via `validation_alias` so no deployment breaks. Judgement call:
do this only if it stays a net simplification — if the aliasing becomes more
code than it saves, the flat class with section comments (what exists today) is
the better answer, and this item should be closed as WONTFIX with that reasoning
recorded. **Difficulty:** M. **Dependencies:** touches C3.

#### M2 — The version string exists in three places

`pyproject.toml` (`version = "0.2.0"`), `Settings.app_version`, and
`create_app(version="0.2.0")`. **Impact:** they will drift, and the one in the
OpenAPI document is the one clients see. **Solution:** single source via
`importlib.metadata.version("media-platform")`, consumed by both `Settings` and
`create_app`. **Difficulty:** S.

#### M3 — Importing the API package requires a fully configured environment

`api/deps.py` imports `worker.celery_app`, which calls `create_celery_app()` at
module scope, which calls `get_settings()` — so importing any API module
constructs `Settings` and fails without `JWT_SECRET`. This directly contradicts
`config.py`'s own docstring ("importing a module must never require a configured
environment"), and it is why `tests/conftest.py` must set an env var before any
import. It also couples the API deployable to the worker package at import time,
against ADR-0001's spirit. **Solution:** build the Celery app lazily behind an
`lru_cache`d `get_celery_app()`; have `get_task_queue()` call it. **Difficulty:**
S. **Dependencies:** none.

#### M4 — A circular import is worked around with function-level imports

`MaintenanceService.repair_settled_jobs` imports `JobService` and
`TERMINAL_TASK_STATUSES` inside the function body. **Impact:** the import graph
has a cycle that is being routed around rather than fixed; function-level
imports hide dependencies from every static tool. **Solution:** the real
boundary is that job-status recomputation belongs to `JobService` and the sweep
is a caller — either inject a `JobService` into `MaintenanceService.__init__`
(consistent with how `storage` is already injected) or move the shared status
logic into `state_machine`. **Difficulty:** S.

#### M5 — Allowed content types are defined twice and can drift into a 500

`Settings.allowed_content_types` gates uploads;
`keys._EXTENSION_FOR_CONTENT_TYPE` maps them to file extensions. They are
independent literals over the same domain. Adding `video/avi` to settings alone
makes `raw_video_key` raise `KeyError` → 500 on `POST /v1/uploads`.
**Solution:** derive `allowed_content_types` from the extension map (or make
one a `frozenset(map.keys())`), and unit-test that every allowed type produces a
key. **Difficulty:** S.

#### M6 — `JobRead` sorts tasks alphabetically instead of in pipeline order

`JobRead.from_job` sorts by `t.name.value`, so the dashboard renders
`detect_highlights, extract_audio, generate_captions, probe, thumbnail,
transcode, transcribe` — the DAG shown backwards and interleaved. **Impact:**
the pipeline visualisation, a headline feature, does not depict the pipeline.
**Solution:** sort by a topological index derived from `pipeline.DEPENDENCIES`
(the data is already there); expose it as `pipeline.TASK_ORDER`.
**Difficulty:** S. Cheap, and visibly improves the demo.

#### M7 — Request-validation errors report only the first failure

`validation_error_handler` takes `exc.errors()[0]`. A client sending three bad
fields fixes one, resubmits, and learns about the next — three round trips.
**Solution:** keep the flat envelope but add a `details: [{loc, msg}]` array to
`ErrorDetail`; update `docs/api-design.md` and the contract test.
**Difficulty:** S.

#### M8 — HTTP metrics are lost when a request raises

`http_metrics_middleware` awaits `call_next` with no `try/finally`, so an
exception escaping the handler stack records neither the counter nor the
histogram. The registered exception handlers cover most cases, but a middleware
failure or a genuinely unhandled error — exactly the events `ApiHighErrorRate`
alerts on — is invisible to the metric that alert reads. **Solution:**
`try/except` recording a `500` label and re-raising. **Difficulty:** S.

#### M9 — `TASK_DURATION` is only observed on success

Failed and retried executions record no duration, so p95 stage latency silently
excludes the slow executions that timed out or died — the most interesting ones.
**Solution:** observe in a `finally` with an `outcome` label, or add a separate
failed-duration histogram. **Difficulty:** S.

#### M10 — Retry backoff has no jitter

`_RETRY_BACKOFF_SECONDS = (5, 30, 120)` is a fixed sequence. When a shared
dependency (MinIO, the database) has a blip, every in-flight task across every
worker retries in lockstep at exactly 5s, then 30s — a synchronised thundering
herd against a service that is already unwell. **Solution:** full jitter
(`random.uniform(0, base)`) or decorrelated jitter; note the ffmpeg/Whisper
stages make herd amplitude real. **Difficulty:** S.

#### M11 — `clamp_window` can produce a highlight past the end of the video

`clamp_window` pads short windows symmetrically — `end=window.end + pad` — with
no upper clamp against the video duration. `start` is clamped at 0; `end` is not
clamped at anything. **Impact:** `highlights.json` can claim an end time beyond
the media. Harmless today (nothing consumes the timestamps yet); an immediate
bug for the clip-generation feature that is the stated next candidate.
**Solution:** thread the known duration into `detect()` and clamp; add the
property test. **Difficulty:** S.

#### M12 — JWTs are stored in `localStorage`, undocumented

`page.tsx` persists the access token in `localStorage`, readable by any script
on the origin. **Impact:** any XSS becomes full account takeover, and the token
survives tab close for its full 30-minute TTL. **Why professionals care:** it is
a real tradeoff with a real answer (in-memory token + `HttpOnly` refresh cookie),
and interviewers ask. **Solution:** minimum bar — document it honestly in
`docs/tradeoffs.md` alongside the deferred refresh-token work. Better — hold the
access token in memory and re-authenticate on reload. **Difficulty:** S to
document, L to fix properly.

#### M13 — The frontend has no linter and no tests

No ESLint config, no `lint` script, zero test files; CI runs `tsc --noEmit` and
`next build`. **Impact:** the backend is held to ruff + bandit + `mypy --strict`
and the frontend to nothing, which is a visible double standard in a repository
whose Quality section is a selling point. **Solution:** `eslint` with
`next/core-web-vitals` + `@typescript-eslint`, a `lint` script, a CI step, and
Vitest + Testing Library covering at least the `lib/api.ts` error mapping and
`UploadPanel`'s three-phase flow. **Difficulty:** M.

#### M14 — CI has no container image scanning and no coverage measurement

`dependency-audit` covers Python and npm packages; nothing scans the built
images (base-image CVEs, the `ffmpeg` apt layer). No job measures test coverage,
so the README's "143 unit tests" is a count of tests, not of what they cover.
**Solution:** add Trivy against the three built images (`continue-on-error`,
matching the existing advisory posture for third-party CVE timing); add
`pytest --cov` with a floor that ratchets rather than a vanity target.
**Difficulty:** S.

#### M15 — Worker liveness proves the metrics thread is alive, not that Celery is consuming

All three worker Deployments probe `GET /` on the Prometheus port. That thread
can serve happily while the Celery consumer is deadlocked, stuck on a hung
socket, or has stopped consuming — precisely the failures a liveness probe
exists to restart. **Solution:** either accept it and document the limitation
honestly next to the existing rationale (which correctly rejects forking
`celery inspect ping` per probe), or serve a small `/healthz` from the same
in-process server that reports the worker's last-heartbeat age from Celery's
`worker_heartbeat` signal. **Difficulty:** M.

#### M16 — The dashboard has no Kubernetes manifests

`frontend.Dockerfile` is built by CI and deployed by Compose, but there is no
Deployment, Service, or Ingress rule for it. `README` presents Kubernetes as the
production target and the dashboard as a feature. **Solution:** add the
manifests (nginx-unprivileged so it satisfies the same PSS-restricted policy the
check script enforces — the stock nginx image binds :80 as root and will fail
it), add the ingress rule, and confirm `check_manifests.py` covers the new
workload. **Difficulty:** M.

#### M17 — `POST /v1/uploads` creates unbounded rows per user

Upload initiation is authenticated but otherwise unlimited: a caller can mint
video rows and presigned URLs in a loop. The 24-hour expiry sweep bounds the
damage but not the rate. **Solution:** apply the existing `rate_limit`
dependency with a per-user identity (the limiter is already generic over scope
and identity), and/or cap concurrent `pending_upload` rows per user the way
active jobs are capped. **Difficulty:** S.

#### M18 — `x-request-id` is taken from the client unvalidated

`main.py` reads the header, binds it into every structured log line, and echoes
it in the response. There is no length or charset bound. **Impact:** a caller
can inject arbitrary (or megabyte-long) content into the log pipeline and into a
response header. **Solution:** accept only a UUID-shaped value, else generate;
cap the length. **Difficulty:** S.

#### M19 — Probe and scrape traffic is logged as normal requests

The request-logging middleware logs `/healthz` (every 10s), `/readyz` (every
5s), and `/metrics` (every scrape) per replica — thousands of lines a day that
carry no information, in the same stream as real traffic. **Solution:** skip
logging for a small set of operational paths, or log them at DEBUG.
**Difficulty:** S.

#### M20 — API replicas have no anti-affinity or topology spread

`replicas: 2` with `PodDisruptionBudget minAvailable: 1` — but nothing stops
both replicas landing on one node, in which case a single node failure takes the
API down and the PDB provided no protection. **Solution:**
`topologySpreadConstraints` over `kubernetes.io/hostname` with
`whenUnsatisfiable: ScheduleAnyway` (so a single-node kind cluster still
schedules). **Difficulty:** S.

#### M21 — Base images are floating tags with no `HEALTHCHECK`

`python:3.12-slim`, `nginx:1.27-alpine`, and `node:22-alpine` are mutable tags;
builds are not reproducible and a rebuilt image can differ from the tested one.
No Dockerfile declares a `HEALTHCHECK` (Compose declares one only for `api`).
**Solution:** pin by digest with a note on the update process (Renovate/
Dependabot if automated); add `HEALTHCHECK` to the API and frontend images.
**Difficulty:** S.

#### M22 — Passwords are never rehashed and tokens cannot be revoked

`verify_password` never calls `check_needs_rehash`, so an Argon2 parameter
increase would apply only to new accounts. There is no logout-side invalidation:
a leaked token is valid for its full TTL. **Solution:** rehash-on-verify is
three lines and belongs in H1's change. Revocation is a real design decision
(a `jti` denylist in Redis, keyed to the token TTL) — implement or document as
deferred, alongside the already-deferred refresh tokens. **Difficulty:** S / M.

---

### Low

Cleanliness, dead code, and small consistency items. Cheap; batch them.

- **L1 — Dead code.** `keys.extension_for` and `celery_app.all_queue_names` are
  defined and never called anywhere in `src`, `tests`, or `scripts`. Delete.
- **L2 — A bare `assert` used as a production invariant.** `celery_app.py:169`
  asserts every task has a route. `python -O` strips it, and ruff's `S101` is
  globally ignored so nothing flags it. Raise a real exception at import.
- **L3 — Dead guard.** `captions.py`: `max(vtt.count("-->"), 0)` — `str.count`
  is never negative.
- **L4 — Parallel dicts.** `keys._ASSET_FILENAMES` and `keys.ASSET_CONTENT_TYPES`
  are keyed by the same enum and must stay in sync by hand. One table of
  `(filename, content_type)` records removes the class of bug.
- **L5 — Stale docs.** `docs/roadmap.md` still says "Milestone 1 — Foundation
  (current)" with all eight complete. `docs/tradeoffs.md` lists
  PodDisruptionBudgets as future work; `api.yaml` has one.
- **L6 — Stale docstring.** `services/pipeline.py`: "task bodies are
  placeholders" — false since Milestone 4. (Rolled into H3.)
- **L7 — Repository hygiene.** `frontend/Media-Processing-Platform.code-workspace`
  is an IDE file staged for commit, and `frontend/tsconfig.tsbuildinfo` is a
  build artifact; `.gitignore` covers `.vscode/` but neither of these. Add
  `*.code-workspace` and `*.tsbuildinfo`, and drop the two files.
- **L8 — Small inefficiencies.** `pipeline.transitive_dependents` recomputes its
  recursion on every call (memoise with `functools.cache`; the graph is static).
  `JobService._upsert_asset` issues one `SELECT` per output (batch by key).
  `ProcessorInput.fetch_asset` does HEAD-then-GET (two round trips where a
  caught 404 on GET would do one).
- **L9 — Alerting maturity.** No `runbook_url` annotations, no recording rules,
  no SLO/burn-rate alerting. The current rules are all symptom thresholds; one
  latency SLO with a multi-window burn-rate alert would demonstrate a level of
  operational thinking the rest of the repo already has.
- **L10 — `TaskRead` omits `max_attempts`,** so the dashboard renders "×2" with
  no denominator. One field, better demo.
- **L11 — `check_manifests.py` could assert more:** probes present on every
  long-running workload, no `:latest`/mutable image tags, NetworkPolicy coverage
  (H11), `runAsGroup` set. The mechanism is good; the policy set is thin.
- **L12 — `shutdown_tracing` leaves `_configured = True`,** so tracing can never
  be reconfigured in-process after shutdown. Only reachable in tests and odd
  restart paths; reset both flags for symmetry with `reset_tracing_after_fork`.
- **L13 — Whisper inference parameters are hardcoded** (`beam_size=5`,
  `vad_filter=True`) while model size, device, and compute type are configurable.
  Move them to settings for consistency.
- **L14 — `db-migrate` Job has no `activeDeadlineSeconds`,** so a migration that
  hangs on a lock blocks the initContainers of every application pod until the
  240s `wait_for_schema` budget expires, with no upper bound on the Job itself.

---

## Part 2 — Phased roadmap

Each phase ends with the repository green: build, ruff, `mypy --strict`, unit
suite, integration suite, manifest policy, frontend typecheck and build, and all
three image builds. Phases are ordered so that later work lands on top of the
safety nets earlier work installs.

### Phase 1 — Safety nets first (H8, M14)

Add the migration/model drift check and coverage measurement **before** writing
any migration, and add image scanning while the CI file is open. Nothing in the
application changes. This phase exists so that Phase 3's schema work is verified
the moment it lands rather than three iterations later.

*Exit:* CI fails on model/migration drift; a coverage number is published.

### Phase 2 — Zero-risk professionalism pass (H3, L1–L7, L12)

Comment rewrites, dead-code deletion, stale-doc fixes, `.gitignore` hygiene.
Entirely mechanical, no behaviour change, and it removes the loudest
student-project signals in the repository. Deliberately early: it is the highest
signal-per-unit-of-risk work available, and it makes every subsequent diff
easier to read.

*Exit:* no milestone references in `backend/src` or `infrastructure`; no dead
code; docs describe the current state.

### Phase 3 — Correctness and data integrity (C1, H1, H5, H9, M11)

The real defects. One migration carries C1's partial unique index, H9's
cascades/checks/server-defaults, and H5's probe-metadata column; the drift check
from Phase 1 guards all three. H1 and M11 are independent one-file fixes that
ride along.

*Exit:* an integration test proves two concurrent job creations produce exactly
one job; a malformed hash returns 401; the pipeline runs one ffprobe per job.

### Phase 4 — Availability and resource bounds (C2, H7, H10, M10, M17)

Every remaining unbounded outbound call and every unset capacity knob. C2 and
H10 complete the deadline/bounds discipline the project already argues for; H7
fixes rolling deploys; M10 and M17 bound retry and admission behaviour.

*Exit:* `test_connection_bounds.py` covers S3 and the pool; a `rollout restart`
under load produces a measured, recorded error count.

### Phase 5 — Configuration and architecture (C3, M1, M2, M3, M4, M5)

Environment validation, the import-time coupling, the circular import, the
duplicated version and content-type tables. M1 is explicitly allowed to end as
WONTFIX with recorded reasoning — the current flat class is defensible.

*Exit:* a prod-marked process refuses to boot on dev credentials; importing
`media_platform.api` needs no environment.

### Phase 6 — API and observability quality (M6, M7, M8, M9, H2, H6, M18, M19, L9, L10)

Pipeline-ordered tasks, full validation detail, metrics that survive failures,
the gauge/counter alert fix, the scrape-cost fix, log hygiene.

*Exit:* the dashboard renders the DAG in DAG order; alerts reference metrics
whose semantics match the query; the platform collector's cost is bounded and
tested.

### Phase 7 — Kubernetes and delivery (H4, H11, M15, M16, M20, M21, L11, L14)

The ConfigMap script becomes a module; NetworkPolicy lands with CI enforcement;
the dashboard gets manifests; images get pinned; the policy checker gets teeth.

*Exit:* `check_manifests.py` enforces network policy and probe coverage; the
full stack including the dashboard runs on kind.

### Phase 8 — Frontend and documentation (H12, M12, M13, M22, plus a README truth pass)

Error handling and conditional polling, ESLint and the first frontend tests, the
localStorage tradeoff documented, and a pass over every measured claim in the
README to confirm it still holds after Phases 1–7 (re-run
`scripts/benchmark.py`; the test counts and the migration-verification claim in
particular will have changed).

*Exit:* no silent catches; the frontend is linted and has tests; every number in
the README was produced by a command in the README.

---

## Change log

*Populated by Step B of the loop as items are implemented. Each entry: what
changed, why the new solution is better, what was verified, and the commit.*

<!-- No items implemented yet. Iteration 1 produced this document only. -->
