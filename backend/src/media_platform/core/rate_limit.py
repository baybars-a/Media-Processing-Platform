"""Redis-backed fixed-window rate limiting.

Why Redis and not an in-process counter: the API runs 2 replicas and autoscales
to 6, so a per-process counter enforces `limit x replicas` — a limit that
loosens exactly when the system is busiest. The counter has to live where every
replica can see it, and Redis is already a dependency with a bounded client.

Why fixed window and not a sliding log: a fixed window admits up to 2x the
limit across a window boundary, and costs one INCR. A sliding log is exact and
costs a sorted-set write plus a range trim per request. For shedding abusive
load — as opposed to metering a paid quota — the boundary burst is irrelevant
and the simpler structure is worth more than the precision.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request

from media_platform.core.config import Settings, get_settings
from media_platform.core.logging import get_logger
from media_platform.core.redis_client import get_redis
from media_platform.services.exceptions import RateLimitedError

logger = get_logger(__name__)


@dataclass(frozen=True)
class RateLimit:
    requests: int
    window_seconds: int


def client_identity(request: Request, *, trusted_proxy_count: int) -> str:
    """The address to attribute this request to.

    X-Forwarded-For is client-controlled: anyone can prepend a fake hop, so
    trusting the leftmost entry lets an attacker mint a fresh identity per
    request and bypass the limit entirely. We therefore count back
    `trusted_proxy_count` hops from the RIGHT — the entries appended by
    infrastructure we actually run — and ignore the header completely when that
    is 0 (the default: direct exposure, no proxy to trust).

    Deployments behind an ingress must set TRUSTED_PROXY_COUNT to the number of
    proxies in front of the API, or every caller shares the ingress's identity
    and the limit becomes global.
    """
    if trusted_proxy_count > 0:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if len(hops) >= trusted_proxy_count:
            return hops[-trusted_proxy_count]
    return request.client.host if request.client else "unknown"


def _window_key(scope: str, identity: str, window_seconds: int, now: float) -> str:
    bucket = int(now // window_seconds)
    return f"ratelimit:{scope}:{identity}:{bucket}"


def enforce(scope: str, identity: str, rule: RateLimit, *, now: float) -> None:
    """Count this request; raise RateLimitedError once the window is spent.

    Fails OPEN when Redis is unreachable. That is a deliberate availability
    choice, not an oversight: this limiter is defence in depth against abuse,
    and a Redis outage is already an incident that /readyz reports. Failing
    closed would convert "the rate limiter is down" into "nobody can log in",
    which is a larger outage than the one being prevented.
    """
    key = _window_key(scope, identity, rule.window_seconds, now)
    try:
        pipe = get_redis().pipeline()
        pipe.incr(key)
        # Set on every request rather than only the first: an EXPIRE that is
        # skipped because the INCR raced another replica leaves an immortal key,
        # which would bar the identity forever.
        pipe.expire(key, rule.window_seconds)
        count = int(pipe.execute()[0])
    except Exception:
        logger.warning("rate_limit_unavailable_failing_open", scope=scope, exc_info=True)
        return

    if count > rule.requests:
        logger.warning("rate_limited", scope=scope, identity=identity, count=count)
        raise RateLimitedError(
            f"too many requests; retry in {rule.window_seconds}s",
            retry_after_seconds=rule.window_seconds,
        )


def rate_limit(scope: str, rule_for: Callable[[Settings], RateLimit]) -> Callable[[Request], None]:
    """Build a FastAPI dependency enforcing `rule_for(settings)` under `scope`.

    The rule is resolved per request from settings rather than captured at
    import time, so limits stay configurable without a redeploy of the routes.
    """

    def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        identity = client_identity(request, trusted_proxy_count=settings.trusted_proxy_count)
        enforce(scope, identity, rule_for(settings), now=time.time())

    return dependency


def auth_rule(settings: Settings) -> RateLimit:
    return RateLimit(requests=settings.auth_rate_limit_per_minute, window_seconds=60)
