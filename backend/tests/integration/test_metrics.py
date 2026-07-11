"""Platform gauges against real infrastructure: the collector reads live
Redis queue depths and PostgreSQL ledger counts on each scrape."""


def test_platform_gauges_reflect_real_state(client) -> None:
    body = client.get("/metrics").text

    # Queue depths for every routed queue, from real Redis.
    for queue in ("media", "transcription", "analysis", "default"):
        assert f'platform_queue_depth{{queue="{queue}"}}' in body

    # Ledger counts for every status, from real PostgreSQL.
    assert 'platform_tasks{status="succeeded"}' in body
    assert 'platform_jobs{status="failed"}' in body
    assert 'platform_videos{status="ready"}' in body
    assert "platform_stuck_tasks" in body

    # With real infra reachable there must be no scrape errors at all.
    assert 'platform_scrape_errors_total{source="redis"}' not in body
    assert 'platform_scrape_errors_total{source="database"}' not in body
