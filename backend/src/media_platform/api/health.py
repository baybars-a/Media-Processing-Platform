"""Liveness vs readiness (consumed by Kubernetes probes in Milestone 7):

- /healthz: the process is up. No dependency checks — a dead Redis must not
  make Kubernetes restart healthy API pods.
- /readyz: dependencies reachable; gates traffic, not restarts.
"""

from typing import Any

import redis
from fastapi import APIRouter, Response, status
from sqlalchemy import text

from media_platform.core.config import get_settings
from media_platform.db.session import get_engine
from media_platform.storage.object_storage import get_object_storage

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(response: Response) -> dict[str, Any]:
    checks: dict[str, bool] = {}

    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:
        checks["database"] = False

    try:
        client = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=2)
        checks["redis"] = bool(client.ping())
    except Exception:
        checks["redis"] = False

    checks["object_storage"] = get_object_storage().ping()

    ready = all(checks.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ready else "not_ready", "checks": checks}
