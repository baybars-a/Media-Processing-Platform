"""Beat-scheduled housekeeping tasks (default queue).

Same commit-then-enqueue ordering as the pipeline runner: the sweep's
transaction commits before any re-dispatch message is sent.
"""

from media_platform.core.logging import get_logger
from media_platform.db.session import session_scope
from media_platform.services.maintenance_service import MaintenanceService
from media_platform.worker.celery_app import celery_app
from media_platform.worker.queueing import CeleryTaskQueue, enqueue_all

logger = get_logger(__name__)


@celery_app.task(name="maintenance.reconcile_stuck_tasks")
def reconcile_stuck_tasks() -> int:
    with session_scope() as session:
        dispatches = MaintenanceService(session).reconcile_stuck_tasks()
    enqueue_all(CeleryTaskQueue(celery_app), dispatches)
    if dispatches:
        logger.warning("reconcile_redispatched", count=len(dispatches))
    return len(dispatches)


@celery_app.task(name="maintenance.expire_stale_uploads")
def expire_stale_uploads() -> int:
    with session_scope() as session:
        return MaintenanceService(session).expire_stale_uploads()
