"""Liveness vs readiness (consumed by Kubernetes probes in Milestone 7):

- /healthz: the process is up. No dependency checks — a dead Redis must not
  make Kubernetes restart healthy API pods.
- /readyz: dependencies reachable; gates traffic, not restarts.
"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from media_platform.core.logging import get_logger
from media_platform.core.redis_client import get_redis
from media_platform.db.session import probe_connection
from media_platform.storage.object_storage import get_object_storage

logger = get_logger(__name__)

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


def _check(name: str, probe: Callable[[], bool]) -> bool:
    """Run one dependency check, converting any failure into False.

    Each check is bounded by its client's own deadline (see config: the
    database and Redis timeouts). That bound is what makes this endpoint safe
    to expose to a probe on a 5s period: a partitioned dependency must cost one
    bounded wait, not a permanently blocked thread from the shared pool that
    every other sync route also draws from.
    """
    try:
        return probe()
    except Exception as exc:
        logger.warning("readiness_check_failed", dependency=name, error=str(exc))
        return False


def _database_ready() -> bool:
    with probe_connection() as conn:
        conn.execute(text("SELECT 1"))
    return True


@router.get("/readyz")
def readyz(response: Response) -> dict[str, Any]:
    checks = {
        "database": _check("database", _database_ready),
        "redis": _check("redis", lambda: bool(get_redis().ping())),
        "object_storage": _check("object_storage", get_object_storage().ping),
    }

    ready = all(checks.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ready else "not_ready", "checks": checks}
