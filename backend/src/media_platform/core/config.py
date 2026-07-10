from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "media-platform"
    environment: str = "dev"  # dev | test | prod
    log_json: bool = True

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/media_platform"
    redis_url: str = "redis://localhost:6379/0"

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


@lru_cache
def get_settings() -> Settings:
    """Cached accessor; call sites depend on this, never on a module-level instance.

    Importing a module must never require a configured environment — that is
    what made the previous `settings = Settings()` global untestable.
    """
    return Settings()
