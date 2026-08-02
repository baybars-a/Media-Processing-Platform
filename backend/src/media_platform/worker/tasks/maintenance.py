"""Beat-scheduled housekeeping tasks (default queue).

Same commit-then-enqueue ordering as the pipeline runner: the sweep's
transaction commits before any re-dispatch message is sent.
"""

from media_platform.core.logging import get_logger
from media_platform.db.session import session_scope
from media_platform.services.maintenance_service import MaintenanceService
from media_platform.storage.object_storage import get_object_storage
from media_platform.worker.celery_app import celery_app
from media_platform.worker.metrics import EXPIRED_UPLOADS, RECONCILED_TASKS
from media_platform.worker.queueing import CeleryTaskQueue, enqueue_all

logger = get_logger(__name__)


@celery_app.task(name="maintenance.reconcile_stuck_tasks")
def reconcile_stuck_tasks() -> int:
    with session_scope() as session:
        service = MaintenanceService(session, get_object_storage())
        dispatches = service.reconcile_stuck_tasks()
        service.repair_settled_jobs()
    enqueue_all(CeleryTaskQueue(celery_app), dispatches)
    if dispatches:
        RECONCILED_TASKS.inc(len(dispatches))
        logger.warning("reconcile_redispatched", count=len(dispatches))
    return len(dispatches)


@celery_app.task(name="maintenance.expire_stale_uploads")
def expire_stale_uploads() -> int:
    with session_scope() as session:
        expired = MaintenanceService(session, get_object_storage()).expire_stale_uploads()
    if expired:
        EXPIRED_UPLOADS.inc(expired)
    return expired
