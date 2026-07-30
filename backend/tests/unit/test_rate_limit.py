"""Rate limiting: window accounting, failure mode, and client attribution.

Attribution gets the most cover here because it is the part that fails
silently: a limiter that can be handed a fresh identity per request is not a
limiter, it is a counter, and nothing about it looks broken in a test that only
checks "the 11th request is rejected".
"""

from dataclasses import dataclass, field
from typing import Any

import pytest

from media_platform.core import rate_limit
from media_platform.core.rate_limit import RateLimit, client_identity, enforce
from media_platform.services.exceptions import RateLimitedError

RULE = RateLimit(requests=3, window_seconds=60)


@dataclass
class FakeRedis:
    counts: dict[str, int] = field(default_factory=dict)
    expiries: list[tuple[str, int]] = field(default_factory=list)
    error: Exception | None = None
    _queued: list[str] = field(default_factory=list)

    def pipeline(self) -> "FakeRedis":
        if self.error is not None:
            raise self.error
        self._queued = []
        return self

    def incr(self, key: str) -> None:
        self._queued.append(key)

    def expire(self, key: str, seconds: int) -> None:
        self.expiries.append((key, seconds))

    def execute(self) -> list[int]:
        key = self._queued[0]
        self.counts[key] = self.counts.get(key, 0) + 1
        return [self.counts[key]]


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(rate_limit, "get_redis", lambda: fake)
    return fake


@dataclass(frozen=True)
class FakeClient:
    host: str


PEER = "203.0.113.9"


@dataclass
class FakeRequest:
    headers: dict[str, str] = field(default_factory=dict)
    client: Any = field(default_factory=lambda: FakeClient(PEER))


class TestWindowAccounting:
    def test_requests_within_the_limit_pass(self, redis: FakeRedis) -> None:
        for _ in range(RULE.requests):
            enforce("auth", "1.2.3.4", RULE, now=0.0)

    def test_the_request_past_the_limit_is_rejected(self, redis: FakeRedis) -> None:
        for _ in range(RULE.requests):
            enforce("auth", "1.2.3.4", RULE, now=0.0)

        with pytest.raises(RateLimitedError) as excinfo:
            enforce("auth", "1.2.3.4", RULE, now=0.0)
        assert excinfo.value.retry_after_seconds == RULE.window_seconds

    def test_a_new_window_starts_fresh(self, redis: FakeRedis) -> None:
        for _ in range(RULE.requests):
            enforce("auth", "1.2.3.4", RULE, now=0.0)

        enforce("auth", "1.2.3.4", RULE, now=float(RULE.window_seconds))

    def test_identities_are_counted_separately(self, redis: FakeRedis) -> None:
        for _ in range(RULE.requests):
            enforce("auth", "1.2.3.4", RULE, now=0.0)

        enforce("auth", "5.6.7.8", RULE, now=0.0)  # unrelated caller, unaffected

    def test_scopes_are_counted_separately(self, redis: FakeRedis) -> None:
        for _ in range(RULE.requests):
            enforce("auth", "1.2.3.4", RULE, now=0.0)

        enforce("uploads", "1.2.3.4", RULE, now=0.0)

    def test_every_request_refreshes_the_expiry(self, redis: FakeRedis) -> None:
        """Setting TTL only on the first INCR leaves an immortal key whenever
        two replicas race — and an immortal counter bars that identity for
        good."""
        enforce("auth", "1.2.3.4", RULE, now=0.0)
        enforce("auth", "1.2.3.4", RULE, now=0.0)

        assert len(redis.expiries) == 2
        assert {seconds for _, seconds in redis.expiries} == {RULE.window_seconds}


class TestFailureMode:
    def test_unreachable_redis_fails_open(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Deliberate: a Redis outage must not become a total login outage.
        The limiter is defence in depth, and /readyz already reports Redis."""
        broken = FakeRedis(error=ConnectionError("redis down"))
        monkeypatch.setattr(rate_limit, "get_redis", lambda: broken)

        for _ in range(RULE.requests * 5):
            enforce("auth", "1.2.3.4", RULE, now=0.0)


class TestClientAttribution:
    def test_forwarded_header_is_ignored_without_trusted_proxies(self) -> None:
        """The default posture. X-Forwarded-For is attacker-controlled, so
        believing it while directly exposed hands out a new identity per
        request — the limit would never be reached by the one caller it exists
        to stop."""
        request = FakeRequest(headers={"x-forwarded-for": "1.1.1.1"})

        assert client_identity(request, trusted_proxy_count=0) == "203.0.113.9"

    def test_spoofed_hops_cannot_shift_attribution(self) -> None:
        """With one real proxy, the trustworthy entry is the one IT appended —
        the rightmost. Everything to the left was supplied by the client."""
        request = FakeRequest(
            headers={"x-forwarded-for": "9.9.9.9, 8.8.8.8, 198.51.100.7"},
        )

        assert client_identity(request, trusted_proxy_count=1) == "198.51.100.7"

    def test_two_proxies_count_two_hops_back(self) -> None:
        request = FakeRequest(headers={"x-forwarded-for": "9.9.9.9, 198.51.100.7, 10.0.0.1"})

        assert client_identity(request, trusted_proxy_count=2) == "198.51.100.7"

    def test_short_header_falls_back_to_the_peer_address(self) -> None:
        """Fewer hops than configured means the request did not arrive through
        the expected chain; trusting it would let a caller shorten the header
        to choose its own bucket."""
        request = FakeRequest(headers={"x-forwarded-for": "9.9.9.9"})

        assert client_identity(request, trusted_proxy_count=2) == "203.0.113.9"

    def test_missing_peer_address_is_attributed_not_crashed(self) -> None:
        assert client_identity(FakeRequest(client=None), trusted_proxy_count=0) == "unknown"
