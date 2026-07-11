"""Drives the whole DAG through JobService against in-memory SQLite,
simulating what the worker runner does — no Celery, no broker."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from media_platform.models.asset import Asset
from media_platform.models.enums import AssetKind, JobStatus, TaskName, TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.task import Task
from media_platform.models.video import Video
from media_platform.services.exceptions import InvalidStateError
from media_platform.services.job_service import AssetOutput, JobService
from media_platform.services.pipeline import TaskDispatch


def run_to_completion(svc: JobService, dispatches: list[TaskDispatch]) -> int:
    """Simulate workers: start and complete every dispatched task, breadth-first."""
    executed = 0
    frontier = list(dispatches)
    while frontier:
        dispatch = frontier.pop(0)
        assert svc.start_task(dispatch.task_row_id) is not None
        frontier.extend(svc.complete_task(dispatch.task_row_id))
        executed += 1
    return executed


class TestCreateJob:
    def test_creates_full_dag_and_dispatches_only_probe(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)

        assert {t.name for t in job.tasks} == set(TaskName)
        assert [d.celery_name for d in dispatches] == ["pipeline.probe"]
        assert dispatches[0].queue == "media"
        assert uploaded_video.status is VideoStatus.PROCESSING
        probe = next(t for t in job.tasks if t.name is TaskName.PROBE)
        assert probe.status is TaskStatus.QUEUED
        assert probe.celery_task_id == dispatches[0].celery_task_id

    def test_rejects_video_not_uploaded(self, session: Session, uploaded_video: Video) -> None:
        uploaded_video.status = VideoStatus.PENDING_UPLOAD
        with pytest.raises(InvalidStateError):
            JobService(session).create_job_for_video(uploaded_video)

    def test_rejects_second_active_job(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        svc.create_job_for_video(uploaded_video)
        uploaded_video.status = VideoStatus.UPLOADED
        with pytest.raises(InvalidStateError):
            svc.create_job_for_video(uploaded_video)


class TestHappyPath:
    def test_full_dag_executes_and_job_succeeds(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)

        executed = run_to_completion(svc, dispatches)

        assert executed == len(TaskName)
        assert job.status is JobStatus.SUCCEEDED
        assert job.finished_at is not None
        assert uploaded_video.status is VideoStatus.READY
        assert all(t.status is TaskStatus.SUCCEEDED for t in job.tasks)
        assert all(t.attempts == 1 for t in job.tasks)


class TestFailurePath:
    def test_permanent_failure_cancels_downstream_and_fails_job(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        job, dispatches = svc.create_job_for_video(uploaded_video)

        # probe succeeds, then extract_audio fails permanently.
        svc.start_task(dispatches[0].task_row_id)
        next_dispatches = svc.complete_task(dispatches[0].task_row_id)
        by_name = {d.celery_name: d for d in next_dispatches}
        audio = by_name["pipeline.extract_audio"]
        svc.start_task(audio.task_row_id)
        svc.fail_task(audio.task_row_id, "corrupt stream")

        statuses = {t.name: t.status for t in job.tasks}
        assert statuses[TaskName.EXTRACT_AUDIO] is TaskStatus.FAILED
        assert statuses[TaskName.TRANSCRIBE] is TaskStatus.CANCELLED
        assert statuses[TaskName.GENERATE_CAPTIONS] is TaskStatus.CANCELLED
        assert statuses[TaskName.DETECT_HIGHLIGHTS] is TaskStatus.CANCELLED
        assert job.status is JobStatus.FAILED

        # Parallel branches already dispatched are untouched: they may still
        # run — and until they settle, the video is not stamped failed.
        assert statuses[TaskName.TRANSCODE] is TaskStatus.QUEUED
        assert uploaded_video.status is VideoStatus.PROCESSING

        # Once the surviving branches settle, the video reflects the failure.
        for name in (TaskName.TRANSCODE, TaskName.THUMBNAIL):
            task = next(t for t in job.tasks if t.name is name)
            svc.start_task(task.id)
            svc.complete_task(task.id)
        assert uploaded_video.status is VideoStatus.FAILED
        assert job.finished_at is not None

    def test_retry_until_exhausted(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        _, dispatches = svc.create_job_for_video(uploaded_video)
        probe_id = dispatches[0].task_row_id

        for attempt in (1, 2):
            task = svc.start_task(probe_id)
            assert task is not None and task.attempts == attempt
            assert svc.retry_task(probe_id, "storage timeout") is True

        task = svc.start_task(probe_id)
        assert task is not None and task.attempts == 3
        assert svc.retry_task(probe_id, "storage timeout") is False  # max_attempts=3

        assert task.status is TaskStatus.FAILED
        assert "retries exhausted" in (task.error or "")


class TestMissingRow:
    def test_start_task_returns_none_for_unknown_id(self, session: Session) -> None:
        from uuid import uuid4

        assert JobService(session).start_task(uuid4()) is None


class TestAtLeastOnceDelivery:
    """start_task branches for redelivered messages (docstring scenarios)."""

    def _running_probe(self, svc: JobService, uploaded_video: Video):
        _, dispatches = svc.create_job_for_video(uploaded_video)
        probe_id = dispatches[0].task_row_id
        task = svc.start_task(probe_id)
        assert task is not None and task.status is TaskStatus.RUNNING
        return probe_id

    def test_duplicate_delivery_after_success_is_dropped(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        probe_id = self._running_probe(svc, uploaded_video)
        svc.complete_task(probe_id)
        assert svc.start_task(probe_id) is None  # ack and drop

    def test_redelivery_of_running_task_is_a_takeover(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        probe_id = self._running_probe(svc, uploaded_video)
        taken_over = svc.start_task(probe_id)  # visibility timeout fired
        assert taken_over is not None
        assert taken_over.status is TaskStatus.RUNNING
        assert taken_over.attempts == 2

    def test_takeover_respects_max_attempts(self, session: Session, uploaded_video: Video) -> None:
        svc = JobService(session)
        probe_id = self._running_probe(svc, uploaded_video)
        assert svc.start_task(probe_id) is not None  # attempts 2
        assert svc.start_task(probe_id) is not None  # attempts 3
        assert svc.start_task(probe_id) is None  # exhausted -> failed
        job = session.scalars(select(Job)).one()
        assert job.status is JobStatus.FAILED
        probe = next(t for t in job.tasks if t.name is TaskName.PROBE)
        assert probe.status is TaskStatus.FAILED
        assert "worker lost" in (probe.error or "")


class TestAssetOutputs:
    def test_complete_records_assets_and_duration(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        _, dispatches = svc.create_job_for_video(uploaded_video)
        probe_id = dispatches[0].task_row_id
        svc.start_task(probe_id)
        svc.complete_task(
            probe_id,
            outputs=(
                AssetOutput(
                    kind=AssetKind.THUMBNAIL,
                    storage_key=f"assets/{uploaded_video.id}/thumbnail.jpg",
                    size_bytes=1234,
                    meta={"width": 640},
                ),
            ),
            video_duration_seconds=42.5,
        )
        asset = session.scalars(select(Asset)).one()
        assert asset.kind is AssetKind.THUMBNAIL
        assert asset.video_id == uploaded_video.id
        assert float(uploaded_video.duration_seconds) == 42.5

    def test_rerun_upserts_instead_of_duplicating(
        self, session: Session, uploaded_video: Video
    ) -> None:
        svc = JobService(session)
        _, dispatches = svc.create_job_for_video(uploaded_video)
        probe_id = dispatches[0].task_row_id
        key = f"assets/{uploaded_video.id}/thumbnail.jpg"

        svc.start_task(probe_id)
        out = AssetOutput(kind=AssetKind.THUMBNAIL, storage_key=key, size_bytes=1, meta={})
        svc.complete_task(probe_id, outputs=(out,))

        # Simulate the idempotent re-run converging on the same row: a second
        # completion attempt for the same storage key must update, not insert.
        svc._upsert_asset(
            session.scalars(select(Task)).first(),
            AssetOutput(kind=AssetKind.THUMBNAIL, storage_key=key, size_bytes=999, meta={}),
        )
        rows = list(session.scalars(select(Asset)))
        assert len(rows) == 1
        assert rows[0].size_bytes == 999
