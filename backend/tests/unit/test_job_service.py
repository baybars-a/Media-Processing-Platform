"""Drives the whole DAG through JobService against in-memory SQLite,
simulating what the worker runner does — no Celery, no broker."""

import pytest
from sqlalchemy.orm import Session

from media_platform.models.enums import JobStatus, TaskName, TaskStatus, VideoStatus
from media_platform.models.video import Video
from media_platform.services.exceptions import InvalidStateError
from media_platform.services.job_service import JobService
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
        assert uploaded_video.status is VideoStatus.FAILED

        # Parallel branches already dispatched are untouched: they may still run.
        assert statuses[TaskName.TRANSCODE] is TaskStatus.QUEUED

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
