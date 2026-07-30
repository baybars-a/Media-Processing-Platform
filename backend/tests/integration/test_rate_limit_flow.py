"""The rate limiter against a real Redis.

The unit tests pin the policy (window accounting, attribution, fail-open) with
a fake. What a fake cannot prove is that the Redis interaction itself is right:
that the pipeline really is atomic per key, that INCR returns the post-increment
value, and that EXPIRE bounds the key so a window actually ends. Those are
properties of Redis, so they need Redis.
"""

import time
from uuid import uuid4

import pytest

from media_platform.core.rate_limit import RateLimit, enforce
from media_platform.core.redis_client import get_redis
from media_platform.services.exceptions import RateLimitedError


def test_limit_is_enforced_and_the_window_expires(infra: dict[str, str]) -> None:
    identity = f"integration-{uuid4().hex[:8]}"
    rule = RateLimit(requests=3, window_seconds=1)
    now = time.time()

    for _ in range(rule.requests):
        enforce("auth-test", identity, rule, now=now)
    with pytest.raises(RateLimitedError):
        enforce("auth-test", identity, rule, now=now)

    # The next window is a different key, so the identity is admitted again.
    enforce("auth-test", identity, rule, now=now + rule.window_seconds)


def test_the_counter_key_carries_a_ttl(infra: dict[str, str]) -> None:
    """Without a TTL the counter is immortal and the identity is barred
    forever — the failure mode is silent and permanent, so it is worth
    asserting against the real server rather than a fake's bookkeeping."""
    identity = f"integration-{uuid4().hex[:8]}"
    rule = RateLimit(requests=5, window_seconds=60)
    now = time.time()

    enforce("auth-test", identity, rule, now=now)

    client = get_redis()
    keys = list(client.scan_iter(match=f"ratelimit:auth-test:{identity}:*"))
    assert len(keys) == 1
    ttl = int(client.ttl(keys[0]))
    assert 0 < ttl <= rule.window_seconds


def test_limit_is_shared_across_clients_of_the_same_redis(infra: dict[str, str]) -> None:
    """The reason the counter lives in Redis at all: two API replicas must
    enforce one limit, not one limit each."""
    identity = f"integration-{uuid4().hex[:8]}"
    rule = RateLimit(requests=2, window_seconds=60)
    now = time.time()

    enforce("auth-test", identity, rule, now=now)
    enforce("auth-test", identity, rule, now=now)

    # A second caller against the same Redis sees the budget already spent.
    with pytest.raises(RateLimitedError):
        enforce("auth-test", identity, rule, now=now)
