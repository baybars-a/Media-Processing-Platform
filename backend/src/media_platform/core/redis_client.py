"""The one place a Redis client is constructed.

Two things were previously wrong wherever a client was built ad hoc, and both
are the kind of defect that only appears under a real fault:

1. `socket_connect_timeout` alone bounds only the handshake. A connection that
   is established and then stalls — the normal shape of a mid-transfer network
   partition — blocks the read forever.
2. A client per call means a TCP connect and teardown on every readiness probe
   and every metric scrape, on every replica.

A module-level client owns a connection pool that reconnects on its own, so
sharing it is both cheaper and no less correct than rebuilding it.
"""

from functools import lru_cache

import redis

from media_platform.core.config import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    """Process-wide client for readiness checks and queue-depth scrapes.

    Not the Celery broker connection — kombu manages its own (celery_app.py).
    """
    settings = get_settings()
    return redis.Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=settings.redis_connect_timeout_seconds,
        socket_timeout=settings.redis_operation_timeout_seconds,
        # Validate an idle pooled connection before reusing it, so a silently
        # dropped connection surfaces as a fast reconnect rather than a hang.
        health_check_interval=30,
        # Fail fast and let the caller record it: these call sites are a health
        # probe and a metrics scrape, where a stale answer now beats a correct
        # answer later. Retrying would multiply the deadline by the retry count.
        retry_on_timeout=False,
    )
