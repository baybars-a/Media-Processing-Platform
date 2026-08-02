"""Dispatch survives a broker that is refusing writes.

Every dispatch reaching enqueue_all has already been COMMITTED as QUEUED
(ADR-0006's ordering contract), which is exactly the state the reconciliation
sweep repairs. So a failed send is a recoverable condition, and treating it as
a request failure would report an error for work the system has durably
accepted — and, mid-loop, would abandon siblings that were still sendable.
"""

from dataclasses import dataclass, field
from uuid import uuid4

from media_platform.services.pipeline import TaskDispatch
from media_platform.worker.queueing import enqueue_all


@dataclass
class FlakyQueue:
    """Refuses the dispatches whose celery_name is listed in `refuse`."""

    refuse: set[str] = field(default_factory=set)
    sent: list[str] = field(default_factory=list)

    def enqueue(self, dispatch: TaskDispatch, *, countdown: int = 0) -> None:
        if dispatch.celery_name in self.refuse:
            raise ConnectionError("broker unreachable")
        self.sent.append(dispatch.celery_name)


def _dispatch(name: str, queue: str = "media") -> TaskDispatch:
    return TaskDispatch(
        task_row_id=uuid4(),
        celery_name=name,
        queue=queue,
        celery_task_id=str(uuid4()),
    )


def test_a_dead_broker_does_not_raise() -> None:
    """The caller has already committed; raising here would surface a 5xx for
    work that will start on its own within one reconciliation interval."""
    queue = FlakyQueue(refuse={"pipeline.probe"})

    assert enqueue_all(queue, [_dispatch("pipeline.probe")]) == 0  # type: ignore[arg-type]


def test_one_refused_dispatch_does_not_strand_its_siblings() -> None:
    """A bare `for` loop with no handler stops at the first failure, leaving
    later dispatches unsent for no reason — the parallel branches of a DAG fan
    out together and must not be coupled through the broker's mood."""
    queue = FlakyQueue(refuse={"pipeline.thumbnail"})
    dispatches = [
        _dispatch("pipeline.transcode"),
        _dispatch("pipeline.thumbnail"),
        _dispatch("pipeline.extract_audio"),
    ]

    sent = enqueue_all(queue, dispatches)  # type: ignore[arg-type]

    assert sent == 2
    assert queue.sent == ["pipeline.transcode", "pipeline.extract_audio"]


def test_healthy_broker_sends_everything() -> None:
    queue = FlakyQueue()
    dispatches = [_dispatch("pipeline.transcode"), _dispatch("pipeline.thumbnail")]

    assert enqueue_all(queue, dispatches) == 2  # type: ignore[arg-type]
    assert len(queue.sent) == 2
