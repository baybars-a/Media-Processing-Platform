"""Worker-side Prometheus metrics, recorded where the truth is: in the runner,
around processor execution. Each worker process serves them on its own HTTP
port (started via the worker_ready signal); Prometheus scrapes every worker
container. Disabled with WORKER_METRICS_PORT=0 (tests)."""

from prometheus_client import CollectorRegistry, Counter, Histogram, start_http_server

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger

logger = get_logger(__name__)

REGISTRY = CollectorRegistry()

TASK_EXECUTIONS = Counter(
    "pipeline_task_executions_total",
    "Task executions by final outcome of this delivery",
    ["task", "outcome"],  # succeeded | failed | retried | dropped
    registry=REGISTRY,
)
TASK_DURATION = Histogram(
    "pipeline_task_duration_seconds",
    "Wall-clock processor duration (successful executions)",
    ["task"],
    buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800),
    registry=REGISTRY,
)
RECONCILED_TASKS = Counter(
    "pipeline_reconciled_tasks_total",
    "Tasks re-dispatched by the reconciliation sweep (should be ~0)",
    registry=REGISTRY,
)
EXPIRED_UPLOADS = Counter(
    "pipeline_expired_uploads_total",
    "Abandoned uploads soft-deleted by the expiry sweep",
    registry=REGISTRY,
)


def start_metrics_server() -> None:
    port = get_settings().worker_metrics_port
    if port <= 0:
        return
    start_http_server(port, registry=REGISTRY)
    logger.info("worker_metrics_server_started", port=port)
