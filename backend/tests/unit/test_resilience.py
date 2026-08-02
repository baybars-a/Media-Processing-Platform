"""Milestone 5 semantics: cancellation, re-run, back-pressure, and the
maintenance sweeps — all against in-memory SQLite."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from media_platform.core.config import get_settings
from media_platform.db.base import utcnow
from media_platform.models.enums import JobStatus, TaskStatus, VideoStatus
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.services.exceptions import (
    InvalidStateError,
    NotFoundError,
    TooManyActiveJobsError,
)
from media_platform.services.job_service import JobService
from media_platform.services.maintenance_service import MaintenanceService
from tests.conftest import FakeStorage


class TestCancellation:
    def test_cancel_before_any_work_settles_immediately(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, _ = svc.create_job_for_video(uploaded_video)

        cancelled = svc.cancel_job(job.id)

        assert cancelled.status is JobStatus.CANCELLED
        assert cancelled.finished_at is not None
        assert all(t.status is TaskStatus.CANCELLED for t in cancelled.tasks)
        # A cancelled upload is still a perfectly good upload.
        assert uploaded_video.status is VideoStatus.UPLOADED

    def test_cancel_with_running_task_waits_for_settlement(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)
        probe_id = dispatches[0].task_row_id
        svc.start_task(probe_id)

        svc.cancel_job(job.id)

        assert job.status is JobStatus.CANCELLED
        # The running probe is not preempted, and the video isn't stamped yet.
        probe = next(t for t in job.tasks if t.status is TaskStatus.RUNNING)
        assert probe is not None
        assert job.finished_at is None
        assert uploaded_video.status is VideoStatus.PROCESSING

        # The running task finishes its work but unblocks nothing.
        new_dispatches = svc.complete_task(probe_id)
        assert new_dispatches == []
        assert job.status is JobStatus.CANCELLED
        assert job.finished_at is not None
        assert uploaded_video.status is VideoStatus.UPLOADED

    def test_cancel_terminal_job_conflicts(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        job, _ = svc.create_job_for_video(uploaded_video)
        svc.cancel_job(job.id)
        with pytest.raises(InvalidStateError):
            svc.cancel_job(job.id)

    def test_cancel_unknown_job(self, session: Session) -> None:
        with pytest.raises(NotFoundError):
            JobService(session).cancel_job(uuid4())

    def test_message_for_cancelled_task_is_dropped(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)
        svc.cancel_job(job.id)
        # The probe message is still in the broker; its delivery must no-op.
        assert svc.start_task(dispatches[0].task_row_id) is None


class TestRerun:
    def test_rerun_after_cancel(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        first, _ = svc.create_job_for_video(uploaded_video)
        svc.cancel_job(first.id)

        second, dispatches = svc.create_job_for_video(uploaded_video)
        assert second.id != first.id
        assert [d.celery_name for d in dispatches] == ["pipeline.probe"]

    def test_rerun_blocked_while_active(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        svc.create_job_for_video(uploaded_video)
        # The video is 'processing', which the startable-status guard rejects
        # before the active-job check even runs.
        with pytest.raises(InvalidStateError):
            svc.create_job_for_video(uploaded_video)

    def test_rerun_allowed_after_failure(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        _, dispatches = svc.create_job_for_video(uploaded_video)
        svc.start_task(dispatches[0].task_row_id)
        svc.fail_task(dispatches[0].task_row_id, "corrupt")
        assert uploaded_video.status is VideoStatus.FAILED

        rerun, _ = svc.create_job_for_video(uploaded_video)
        assert rerun.status is JobStatus.QUEUED
        assert uploaded_video.status is VideoStatus.PROCESSING


class TestBackPressure:
    def test_cap_rejects_new_jobs(
        self,
        session: Session,
        user: User,
        uploaded_video: Video,
        settings_override: pytest.MonkeyPatch,
    ) -> None:
        settings_override.setenv("MAX_ACTIVE_JOBS_PER_USER", "1")
        svc = JobService(session)
        svc.create_job_for_video(uploaded_video)

        second_video = Video(
            owner_id=user.id,
            original_filename="second.mp4",
            storage_key="raw/second/original.mp4",
            size_bytes=10,
            content_type="video/mp4",
            status=VideoStatus.UPLOADED,
        )
        session.add(second_video)
        session.flush()
        with pytest.raises(TooManyActiveJobsError):
            svc.create_job_for_video(second_video)

    def test_cap_is_per_user(
        self,
        session: Session,
        uploaded_video: Video,
        settings_override: pytest.MonkeyPatch,
    ) -> None:
        settings_override.setenv("MAX_ACTIVE_JOBS_PER_USER", "1")
        svc = JobService(session)
        svc.create_job_for_video(uploaded_video)

        other = User(email="other@example.com", password_hash="x")
        session.add(other)
        session.flush()
        other_video = Video(
            owner_id=other.id,
            original_filename="other.mp4",
            storage_key="raw/other/original.mp4",
            size_bytes=10,
            content_type="video/mp4",
            status=VideoStatus.UPLOADED,
        )
        session.add(other_video)
        session.flush()
        job, _ = svc.create_job_for_video(other_video)  # other user: not capped
        assert job.status is JobStatus.QUEUED


class TestReconciliation:
    def test_stuck_queued_task_is_redispatched_once(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)
        probe = next(t for t in job.tasks if t.status is TaskStatus.QUEUED)
        probe.queued_at = utcnow() - timedelta(seconds=get_settings().stuck_queued_seconds + 60)
        session.flush()

        maintenance = MaintenanceService(session, FakeStorage().as_storage())
        redispatched = maintenance.reconcile_stuck_tasks()
        assert [d.task_row_id for d in redispatched] == [probe.id]
        assert redispatched[0].celery_task_id != dispatches[0].celery_task_id

        # queued_at was bumped: the next sweep leaves it alone.
        assert maintenance.reconcile_stuck_tasks() == []

    def test_stuck_running_task_is_redispatched(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        _, dispatches = svc.create_job_for_video(uploaded_video)
        task = svc.start_task(dispatches[0].task_row_id)
        assert task is not None
        task.started_at = utcnow() - timedelta(seconds=get_settings().stuck_running_seconds + 60)
        session.flush()

        redispatched = MaintenanceService(
            session, FakeStorage().as_storage()
        ).reconcile_stuck_tasks()
        assert [d.task_row_id for d in redispatched] == [task.id]

    def test_fresh_tasks_are_left_alone(self, session: Session, uploaded_video: Video) -> None:
        JobService(session).create_job_for_video(uploaded_video)
        assert MaintenanceService(session, FakeStorage().as_storage()).reconcile_stuck_tasks() == []

    def test_cancelled_jobs_are_not_resurrected(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, _ = svc.create_job_for_video(uploaded_video)
        stale = utcnow() - timedelta(days=1)
        for t in job.tasks:
            t.queued_at = stale
        svc.cancel_job(job.id)
        assert MaintenanceService(session, FakeStorage().as_storage()).reconcile_stuck_tasks() == []


class TestUploadExpiry:
    def _pending_video(self, session: Session, user: User, *, age_seconds: int) -> Video:
        video = Video(
            owner_id=user.id,
            original_filename="x.mp4",
            storage_key=f"raw/{uuid4()}/original.mp4",
            size_bytes=10,
            content_type="video/mp4",
            status=VideoStatus.PENDING_UPLOAD,
            created_at=utcnow() - timedelta(seconds=age_seconds),
        )
        session.add(video)
        session.flush()
        return video

    def test_abandoned_upload_is_soft_deleted_and_its_bytes_reclaimed(
        self, session: Session, user: User, storage: FakeStorage
    ) -> None:
        expiry = get_settings().upload_expiry_seconds
        stale = self._pending_video(session, user, age_seconds=expiry + 3600)
        fresh = self._pending_video(session, user, age_seconds=60)

        assert MaintenanceService(session, storage.as_storage()).expire_stale_uploads() == 1
        assert stale.deleted_at is not None
        assert fresh.deleted_at is None
        # Soft-deleting the row without reclaiming the object leaks the bytes
        # permanently: nothing else in the system ever revisits that key.
        assert storage.deleted == [stale.storage_key]

    def test_completed_videos_are_never_expired(
        self, session: Session, uploaded_video: Video, storage: FakeStorage
    ) -> None:
        uploaded_video.created_at = utcnow() - timedelta(days=30)
        session.flush()
        assert MaintenanceService(session, storage.as_storage()).expire_stale_uploads() == 0
        assert uploaded_video.deleted_at is None
        assert storage.deleted == []

    def test_row_survives_a_failed_reclamation_so_the_next_sweep_retries(
        self, session: Session, user: User
    ) -> None:
        """The ordering contract: never mark a row whose bytes still exist.
        Marking first would strand the object where no query can find it."""
        expiry = get_settings().upload_expiry_seconds
        stale = self._pending_video(session, user, age_seconds=expiry + 3600)
        failing = FakeStorage(delete_error=OSError("storage unavailable"))

        assert MaintenanceService(session, failing.as_storage()).expire_stale_uploads() == 0
        assert stale.deleted_at is None

        # Storage recovers; the next sweep completes the reclamation.
        recovered = FakeStorage()
        assert MaintenanceService(session, recovered.as_storage()).expire_stale_uploads() == 1
        assert stale.deleted_at is not None
        assert recovered.deleted == [stale.storage_key]


class TestSettledJobRepair:
    def test_zombie_job_is_resynced(self, session: Session, uploaded_video: Video) -> None:
        """A job stuck 'running' with all tasks succeeded (pre-fix data) is
        healed to succeeded, settling the video too."""
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)
        frontier = list(dispatches)
        while frontier:
            d = frontier.pop(0)
            svc.start_task(d.task_row_id)
            frontier.extend(svc.complete_task(d.task_row_id))
        # Forge the historical corruption.
        job.status = JobStatus.RUNNING
        job.finished_at = None
        uploaded_video.status = VideoStatus.PROCESSING
        session.flush()

        assert MaintenanceService(session, FakeStorage().as_storage()).repair_settled_jobs() == 1
        assert job.status is JobStatus.SUCCEEDED
        assert job.finished_at is not None
        assert uploaded_video.status is VideoStatus.READY

    def test_healthy_active_jobs_are_untouched(
        self, session: Session, uploaded_video: Video
    ) -> None:
        JobService(session).create_job_for_video(uploaded_video)  # probe queued
        assert MaintenanceService(session, FakeStorage().as_storage()).repair_settled_jobs() == 0
