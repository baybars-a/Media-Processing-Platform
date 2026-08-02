"""API-side Prometheus metrics (Milestone 6).

Two kinds of signal live here:

1. HTTP metrics, recorded by middleware. Labels use the ROUTE TEMPLATE
   (`/v1/videos/{video_id}`), never the raw path — raw paths embed UUIDs and
   would explode label cardinality.

2. The platform collector: system-level gauges computed AT SCRAPE TIME from
   the durable state we already keep — queue depth from Redis, job/task/video
   counts and stuck-task counts from PostgreSQL (ADR-0004's ledger doubling as
   the monitoring source). Each sub-collector is failure-isolated: a dead
   Redis must not take down the whole scrape, it must show up IN the scrape
   (platform_scrape_errors_total).

A dedicated registry keeps this module import-once-safe under test re-imports.
"""

import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import timedelta
from typing import cast

from fastapi import APIRouter, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import func, select

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger
from media_platform.core.redis_client import get_redis
from media_platform.db.base import utcnow
from media_platform.db.session import probe_connection
from media_platform.models.enums import JobStatus, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.services import pipeline
from media_platform.worker.metrics import ENQUEUE_FAILURES

logger = get_logger(__name__)

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests by route template",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency by route template",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY,
)
SCRAPE_ERRORS = Counter(
    "platform_scrape_errors_total",
    "Platform collector sub-collections that failed",
    ["source"],
    registry=REGISTRY,
)

# Defined worker-side (both processes dispatch), exposed here too so a broker
# refusing the API's enqueues is visible on the API's own scrape target.
REGISTRY.register(ENQUEUE_FAILURES)


class PlatformCollector(Collector):
    """System gauges derived from Redis and PostgreSQL on each scrape."""

    def collect(self) -> Iterable[GaugeMetricFamily]:
        yield from self._queue_depths()
        yield from self._ledger_counts()

    def _queue_depths(self) -> Iterable[GaugeMetricFamily]:
        depth = GaugeMetricFamily(
            "platform_queue_depth",
            "Messages waiting in each Celery queue (Redis LLEN)",
            labels=["queue"],
        )
        try:
            client = get_redis()
            for queue in sorted({*pipeline.QUEUES, "default"}):
                # sync client: llen returns int (the async overload confuses mypy)
                depth.add_metric([queue], float(cast("int", client.llen(queue))))
        except Exception:
            SCRAPE_ERRORS.labels(source="redis").inc()
            logger.exception("metrics_scrape_redis_failed")
            return
        yield depth

    def _ledger_counts(self) -> Iterable[GaugeMetricFamily]:
        tasks = GaugeMetricFamily("platform_tasks", "Task rows by status", labels=["status"])
        jobs = GaugeMetricFamily("platform_jobs", "Job rows by status", labels=["status"])
        videos = GaugeMetricFamily("platform_videos", "Video rows by status", labels=["status"])
        stuck = GaugeMetricFamily(
            "platform_stuck_tasks",
            "Tasks past their reconciliation deadlines (should be ~0)",
        )
        try:
            settings = get_settings()
            now = utcnow()
            # A scrape must never outlive its scrape interval: probe_connection
            # bounds both the connect and every statement below.
            with probe_connection() as conn:
                for family, model in ((tasks, Task), (jobs, Job), (videos, Video)):
                    rows = conn.execute(
                        select(model.status, func.count()).group_by(model.status)
                    ).all()
                    counts = {status: count for status, count in rows}
                    statuses = {Task: TaskStatus, Job: JobStatus, Video: VideoStatus}[model]
                    for status in statuses:
                        family.add_metric([status.value], float(counts.get(status, 0)))

                stuck_count = conn.scalar(
                    select(func.count())
                    .select_from(Task)
                    .join(Job, Task.job_id == Job.id)
                    .where(
                        Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                        (
                            (Task.status == TaskStatus.QUEUED)
                            & (
                                Task.queued_at
                                < now - timedelta(seconds=settings.stuck_queued_seconds)
                            )
                        )
                        | (
                            (Task.status == TaskStatus.RUNNING)
                            & (
                                Task.started_at
                                < now - timedelta(seconds=settings.stuck_running_seconds)
                            )
                        ),
                    )
                )
                stuck.add_metric([], float(stuck_count or 0))
        except Exception:
            SCRAPE_ERRORS.labels(source="database").inc()
            logger.exception("metrics_scrape_database_failed")
            return
        yield tasks
        yield jobs
        yield videos
        yield stuck


REGISTRY.register(PlatformCollector())

router = APIRouter(tags=["health"])


@router.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


async def http_metrics_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    started = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    route_path = getattr(route, "path", "unmatched")
    if route_path != "/metrics":  # scraping must not meter itself
        HTTP_REQUESTS.labels(
            method=request.method, route=route_path, status=str(response.status_code)
        ).inc()
        HTTP_DURATION.labels(method=request.method, route=route_path).observe(
            time.perf_counter() - started
        )
    return response
