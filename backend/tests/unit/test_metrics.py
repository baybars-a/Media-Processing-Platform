"""The /metrics endpoint must always serve — a dead dependency shows up as a
scrape-error metric, never as a 500."""

from fastapi.testclient import TestClient

from media_platform.api.main import app


def test_metrics_endpoint_serves_and_meters_requests() -> None:
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        body = client.get("/metrics").text

    assert 'http_requests_total{method="GET",route="/healthz",status="200"}' in body
    assert "http_request_duration_seconds_bucket" in body


def test_metrics_endpoint_does_not_meter_itself() -> None:
    with TestClient(app) as client:
        client.get("/metrics")
        body = client.get("/metrics").text
    assert 'route="/metrics"' not in body


def test_platform_collector_survives_missing_infrastructure() -> None:
    """Without real Postgres/Redis the scrape must still return 200; failures
    surface as platform_scrape_errors_total instead of an exception."""
    with TestClient(app) as client:
        response = client.get("/metrics")
    assert response.status_code == 200
    # Whichever sub-collectors failed were counted; whichever worked emitted
    # gauges. Either way the metric families exist in the exposition.
    assert (
        "platform_scrape_errors_total" in response.text or "platform_queue_depth" in response.text
    )
