"""The /metrics endpoint must always serve — a dead dependency shows up as a
scrape-error metric, never as a 500.

Dependency failure is injected, never obtained by leaving real infrastructure
switched off. That distinction matters: this file previously reached out to
localhost Postgres/Redis and hung the entire unit suite on any machine where
those ports blackhole rather than refuse. A unit test must not have a network
in its failure modes. The live-infrastructure counterpart to this file is
tests/integration/test_metrics.py.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine

from media_platform.api import metrics
from media_platform.api.main import app
from media_platform.db.base import Base
from media_platform.models.enums import JobStatus


def _unreachable(*_args: object, **_kwargs: object) -> Iterator[None]:
    raise ConnectionError("injected: dependency unreachable")


@pytest.fixture
def no_infrastructure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both platform sub-collectors fail, instantly and deterministically."""
    monkeypatch.setattr(metrics, "get_redis", _unreachable)
    monkeypatch.setattr(metrics, "probe_connection", _unreachable)


@pytest.mark.usefixtures("no_infrastructure")
def test_metrics_endpoint_serves_and_meters_requests() -> None:
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        body = client.get("/metrics").text

    assert 'http_requests_total{method="GET",route="/healthz",status="200"}' in body
    assert "http_request_duration_seconds_bucket" in body


@pytest.mark.usefixtures("no_infrastructure")
def test_metrics_endpoint_does_not_meter_itself() -> None:
    with TestClient(app) as client:
        client.get("/metrics")
        body = client.get("/metrics").text
    assert 'route="/metrics"' not in body


@pytest.mark.usefixtures("no_infrastructure")
def test_platform_collector_survives_missing_infrastructure() -> None:
    """Every dependency down: the scrape still returns 200, and each failed
    sub-collector is counted rather than propagated."""
    with TestClient(app) as client:
        response = client.get("/metrics")

    assert response.status_code == 200
    assert 'platform_scrape_errors_total{source="redis"}' in response.text
    assert 'platform_scrape_errors_total{source="database"}' in response.text


def test_one_dead_dependency_does_not_suppress_the_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failure isolation is per sub-collector: Redis being down must not cost
    us the ledger gauges. This is the property PlatformCollector's split
    try/except exists for, and it also exercises the ledger SQL itself —
    against SQLite, so the test stays hermetic."""
    monkeypatch.setattr(metrics, "get_redis", _unreachable)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    @contextmanager
    def sqlite_probe() -> Iterator[Connection]:
        with engine.connect() as conn:
            yield conn

    monkeypatch.setattr(metrics, "probe_connection", sqlite_probe)

    families = {family.name: family for family in metrics.PlatformCollector().collect()}

    assert "platform_queue_depth" not in families  # the failed sub-collector
    # ...while every ledger gauge is still produced, one sample per status.
    assert {"platform_tasks", "platform_jobs", "platform_videos"} <= set(families)
    assert {sample.labels["status"] for sample in families["platform_jobs"].samples} == {
        status.value for status in JobStatus
    }
    engine.dispose()
