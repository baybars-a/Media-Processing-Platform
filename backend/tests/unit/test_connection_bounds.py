"""Every outbound connection carries a deadline.

Regression cover for a real outage-shaped defect: the engine was built without
`connect_timeout`, the Redis clients set only `socket_connect_timeout`, and the
S3 client set neither. All three bound nothing when a dependency's host accepts
the route but never answers — the shape of a network partition, as opposed to a
refused connection. Because every API route is sync `def`, each such call
permanently consumed one thread from the shared AnyIO pool; readiness probes
alone exhausted it.

These assertions are deliberately about configuration rather than behaviour:
reproducing a blackholed socket in a unit test would reintroduce exactly the
network dependency that made this defect invisible in the first place.
"""

import pytest

from media_platform.core.config import Settings, get_settings
from media_platform.core.redis_client import get_redis
from media_platform.db.session import _connect_args
from media_platform.storage.object_storage import get_object_storage


def _settings(url: str) -> Settings:
    return Settings(database_url=url, jwt_secret="x" * 32)


def test_postgres_engine_gets_a_connect_deadline() -> None:
    args = _connect_args(_settings("postgresql+psycopg://u:p@db:5432/media"))
    assert args["connect_timeout"] > 0


def test_sqlite_engine_gets_no_libpq_arguments() -> None:
    """SQLite has no connect_timeout parameter; passing one would raise."""
    assert _connect_args(_settings("sqlite:///:memory:")) == {}


def test_redis_client_bounds_both_connect_and_read(
    settings_override: pytest.MonkeyPatch,
) -> None:
    """socket_connect_timeout alone is the bug: it bounds the handshake only.
    A connection that establishes and then stalls needs socket_timeout."""
    get_redis.cache_clear()
    try:
        kwargs = get_redis().get_connection_kwargs()
        assert kwargs["socket_connect_timeout"] == get_settings().redis_connect_timeout_seconds
        assert kwargs["socket_timeout"] == get_settings().redis_operation_timeout_seconds
    finally:
        get_redis.cache_clear()


def test_object_storage_client_bounds_connect_read_and_retries(
    settings_override: pytest.MonkeyPatch,
) -> None:
    """botocore's defaults are 60s connect and 60s read across 5 attempts, so
    an unconfigured client can block a caller for roughly ten minutes. `head()`
    is on the upload-completion path and `ping()` runs on every readiness
    probe."""
    get_object_storage.cache_clear()
    try:
        settings = get_settings()
        config = get_object_storage()._internal.meta.config
        assert config.connect_timeout == settings.object_storage_connect_timeout_seconds
        assert config.read_timeout == settings.object_storage_read_timeout_seconds
        # botocore resolves the "max_attempts" retry count to total calls by
        # adding one; asserting the resolved value keeps that off-by-one honest.
        assert config.retries["total_max_attempts"] == settings.object_storage_max_retries + 1
        # "standard" honours the deadlines per attempt; "legacy" does not.
        assert config.retries["mode"] == "standard"
    finally:
        get_object_storage.cache_clear()


def test_object_storage_read_deadline_allows_large_transfers() -> None:
    """The same client streams multi-gigabyte transcode inputs, so the read
    deadline must not be as tight as the one guarding a Redis round trip."""
    settings = get_settings()
    assert settings.object_storage_read_timeout_seconds > settings.redis_operation_timeout_seconds
