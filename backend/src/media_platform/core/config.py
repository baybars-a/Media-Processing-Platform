from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "media-platform"
    app_version: str = "0.2.0"
    environment: str = "dev"  # dev | test | prod
    log_json: bool = True

    # Distributed tracing. The field names deliberately match the OTel
    # specification's environment variables, so operators configure this with
    # the names every other OTel component uses rather than a local dialect.
    # Unset endpoint = tracing off, no SDK installed, no collector required.
    otel_exporter_otlp_endpoint: str | None = None
    # 1.0 on purpose: the unit of interest is a job, and jobs are rare and
    # expensive relative to HTTP requests. Sampling would preferentially
    # discard the slow outliers a trace exists to explain.
    otel_traces_sampler_ratio: float = 1.0

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/media_platform"
    redis_url: str = "redis://localhost:6379/0"

    # Deadlines for every outbound call. These are availability controls, not
    # tuning knobs: all API routes are sync `def`, so they share Starlette's
    # bounded AnyIO threadpool. An unbounded call there does not produce a slow
    # request — it permanently consumes a thread, and enough of them stop the
    # process serving anything at all. A dependency that blackholes packets
    # (partition, firewall, dead LB) never refuses the connection, so only an
    # explicit timeout ends the wait.
    database_connect_timeout_seconds: int = 5
    # Applied per-probe via SET LOCAL, so it bounds health/metrics queries
    # without capping legitimately long worker transactions.
    database_probe_timeout_ms: int = 2000
    redis_connect_timeout_seconds: float = 2.0
    redis_operation_timeout_seconds: float = 2.0
    # Object storage gets a longer read deadline than the others: the same
    # client streams multi-gigabyte transcode inputs and outputs, so a 2s read
    # timeout would abort legitimate transfers. The connect deadline stays
    # short, because establishing a connection is fast or broken.
    object_storage_connect_timeout_seconds: float = 3.0
    object_storage_read_timeout_seconds: float = 60.0
    # Retries, not total attempts: 2 here means at most 3 calls. Bounds the
    # worst case at roughly 3 x (connect + read) rather than botocore's default
    # of five attempts, which is where the ~10 minute stall came from.
    object_storage_max_retries: int = 2

    # Internal endpoint: reachable from api/worker containers.
    # Public endpoint: reachable from the user's browser; presigned URLs are
    # signed against it because the hostname is part of the signature.
    object_storage_endpoint: str = "http://localhost:9000"
    object_storage_public_endpoint: str = "http://localhost:9000"
    object_storage_access_key: str = "minioadmin"
    object_storage_secret_key: str = "minioadmin"  # noqa: S105 - local MinIO default, overridden everywhere real
    object_storage_bucket: str = "media"
    # Dev convenience only (MinIO); in AWS the bucket is provisioned, not created by the app.
    object_storage_create_bucket: bool = False

    upload_url_ttl_seconds: int = 900
    download_url_ttl_seconds: int = 900
    max_upload_bytes: int = 5 * 1024**3  # 5 GiB
    allowed_content_types: frozenset[str] = frozenset(
        {"video/mp4", "video/quicktime", "video/x-matroska", "video/webm"}
    )

    # No default: the process must refuse to boot without an explicit secret.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30

    # Redis redelivers an unacked message after this many seconds — the
    # recovery clock when a worker dies mid-task. Must exceed the longest
    # legitimate task; dev/demo environments set it low (~60s) so the
    # kill-a-worker demo recovers quickly.
    celery_visibility_timeout_seconds: int = 3 * 60 * 60
    # Hard ceiling on a single ffmpeg/ffprobe invocation.
    ffmpeg_timeout_seconds: int = 15 * 60

    # Whisper (faster-whisper/CTranslate2). The model loads once per worker
    # process; tests/CI use "tiny" to stay fast, dev/demo "base".
    whisper_model_size: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # Back-pressure: bound acceptance before shedding load (queue-design.md).
    max_active_jobs_per_user: int = 5

    # Request-rate limiting on the auth endpoints. They are the only routes
    # that are both unauthenticated and expensive — Argon2id is deliberately
    # CPU-costly — which makes them a free exhaustion primitive and an
    # unmetered target for credential stuffing.
    rate_limit_enabled: bool = True
    # 20/min per identity. Chosen to be far below what an attacker needs to be
    # effective (20 Argon2 hashes a minute is negligible CPU) while staying
    # above what a shared NAT egress or a demo script loop legitimately does —
    # a limit that fires on real users gets switched off, and then protects
    # nothing.
    auth_rate_limit_per_minute: int = 20
    # Number of proxies in front of this API whose X-Forwarded-For entries can
    # be believed. 0 means "trust nothing": the header is client-controlled, so
    # trusting it while directly exposed lets a caller forge a new identity per
    # request. Behind an ingress this MUST be set, or every caller is
    # attributed to the ingress and shares one bucket.
    trusted_proxy_count: int = 0

    # Reconciliation sweep (ADR-0006 gap): a QUEUED row this old with no
    # worker claim means its message was lost — re-enqueue it. A RUNNING row
    # is only presumed lost well after the visibility timeout would have
    # redelivered it (i.e. the message itself is gone, e.g. Redis wipe).
    reconcile_interval_seconds: int = 60
    stuck_queued_seconds: int = 300
    stuck_running_grace_seconds: int = 600  # added on top of the visibility timeout

    # pending_upload videos older than this were abandoned mid-upload.
    upload_expiry_seconds: int = 24 * 60 * 60
    upload_expiry_interval_seconds: int = 600

    # Prometheus HTTP server inside each worker process; 0 disables (tests).
    worker_metrics_port: int = 9100

    # Browser origins allowed to call the API (the dashboard). JSON list in
    # env, e.g. CORS_ALLOW_ORIGINS='["https://app.example.com"]'. Never "*":
    # we use Authorization headers, and explicit origins keep that honest.
    cors_allow_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]

    @property
    def stuck_running_seconds(self) -> int:
        return self.celery_visibility_timeout_seconds + self.stuck_running_grace_seconds


@lru_cache
def get_settings() -> Settings:
    """Cached accessor; call sites depend on this, never on a module-level instance.

    Importing a module must never require a configured environment — that is
    what made the previous `settings = Settings()` global untestable.
    """
    return Settings()
