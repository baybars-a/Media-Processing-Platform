import pytest

from media_platform.models.enums import JobStatus, TaskName, TaskStatus
from media_platform.models.task import Task
from media_platform.services.exceptions import IllegalTransitionError
from media_platform.services.state_machine import (
    derive_job_status,
    job_is_settled,
    transition_task,
)


def make_task(status: TaskStatus = TaskStatus.PENDING) -> Task:
    return Task(name=TaskName.PROBE, status=status)


class TestTransitionTask:
    def test_happy_path_sets_timestamps(self) -> None:
        task = make_task()
        transition_task(task, TaskStatus.QUEUED)
        assert task.queued_at is not None
        transition_task(task, TaskStatus.RUNNING)
        assert task.started_at is not None
        transition_task(task, TaskStatus.SUCCEEDED)
        assert task.finished_at is not None

    def test_retry_is_running_to_queued(self) -> None:
        task = make_task(TaskStatus.RUNNING)
        transition_task(task, TaskStatus.QUEUED)
        assert task.status is TaskStatus.QUEUED

    @pytest.mark.parametrize(
        ("frm", "to"),
        [
            (TaskStatus.PENDING, TaskStatus.RUNNING),  # must be queued first
            (TaskStatus.PENDING, TaskStatus.SUCCEEDED),
            (TaskStatus.QUEUED, TaskStatus.SUCCEEDED),  # must run first
            (TaskStatus.SUCCEEDED, TaskStatus.RUNNING),  # terminal states are final
            (TaskStatus.FAILED, TaskStatus.QUEUED),
            (TaskStatus.CANCELLED, TaskStatus.RUNNING),
        ],
    )
    def test_illegal_transitions_raise(self, frm: TaskStatus, to: TaskStatus) -> None:
        task = make_task(frm)
        with pytest.raises(IllegalTransitionError):
            transition_task(task, to)


class TestDeriveJobStatus:
    def test_all_pending_is_queued(self) -> None:
        assert derive_job_status([TaskStatus.PENDING, TaskStatus.QUEUED]) is JobStatus.QUEUED

    def test_any_running_is_running(self) -> None:
        assert derive_job_status([TaskStatus.RUNNING, TaskStatus.PENDING]) is JobStatus.RUNNING

    def test_partial_success_is_running(self) -> None:
        assert derive_job_status([TaskStatus.SUCCEEDED, TaskStatus.PENDING]) is JobStatus.RUNNING

    def test_any_failure_wins(self) -> None:
        assert (
            derive_job_status([TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.RUNNING])
            is JobStatus.FAILED
        )

    def test_all_succeeded(self) -> None:
        assert derive_job_status([TaskStatus.SUCCEEDED] * 7) is JobStatus.SUCCEEDED

    def test_cancelled_without_failure(self) -> None:
        assert (
            derive_job_status([TaskStatus.SUCCEEDED, TaskStatus.CANCELLED]) is JobStatus.CANCELLED
        )


def test_job_is_settled() -> None:
    assert job_is_settled([TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED])
    assert not job_is_settled([TaskStatus.SUCCEEDED, TaskStatus.RUNNING])
    assert not job_is_settled([TaskStatus.PENDING])
