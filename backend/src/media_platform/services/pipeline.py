"""The processing pipeline as data: the task DAG, queue routing, and the pure
functions the dispatcher (ADR-0006) is built from.

Milestone 2 note: task bodies are placeholders; the DAG, routing, and dispatch
mechanics are the real deliverable and do not change when ffmpeg/Whisper land.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

from media_platform.models.enums import TaskName, TaskStatus
from media_platform.models.task import Task

PIPELINE_VERSION = 1

# task -> set of tasks that must SUCCEED first
DEPENDENCIES: Mapping[TaskName, frozenset[TaskName]] = {
    TaskName.PROBE: frozenset(),
    TaskName.TRANSCODE: frozenset({TaskName.PROBE}),
    TaskName.THUMBNAIL: frozenset({TaskName.PROBE}),
    TaskName.EXTRACT_AUDIO: frozenset({TaskName.PROBE}),
    TaskName.TRANSCRIBE: frozenset({TaskName.EXTRACT_AUDIO}),
    TaskName.GENERATE_CAPTIONS: frozenset({TaskName.TRANSCRIBE}),
    TaskName.DETECT_HIGHLIGHTS: frozenset({TaskName.TRANSCRIBE}),
}

QUEUE_FOR_TASK: Mapping[TaskName, str] = {
    TaskName.PROBE: "media",
    TaskName.TRANSCODE: "media",
    TaskName.THUMBNAIL: "media",
    TaskName.EXTRACT_AUDIO: "media",
    TaskName.TRANSCRIBE: "transcription",
    TaskName.GENERATE_CAPTIONS: "analysis",
    TaskName.DETECT_HIGHLIGHTS: "analysis",
}

QUEUES = frozenset(QUEUE_FOR_TASK.values())


def celery_task_name(name: TaskName) -> str:
    return f"pipeline.{name.value}"


@dataclass(frozen=True)
class TaskDispatch:
    """Everything needed to enqueue one task. Returned by the job service so
    the *caller* can send it after the transaction commits — enqueueing inside
    the transaction would race the worker against an uncommitted row."""

    task_row_id: UUID
    celery_name: str
    queue: str
    celery_task_id: str


def ready_tasks(tasks: Iterable[Task]) -> list[Task]:
    """PENDING tasks whose dependencies have all SUCCEEDED."""
    by_name = {t.name: t for t in tasks}
    return [
        t
        for t in by_name.values()
        if t.status is TaskStatus.PENDING
        and all(by_name[dep].status is TaskStatus.SUCCEEDED for dep in DEPENDENCIES[t.name])
    ]


def transitive_dependents(name: TaskName) -> frozenset[TaskName]:
    """Everything downstream of `name` — cancelled when `name` fails permanently."""
    dependents = {t for t, deps in DEPENDENCIES.items() if name in deps}
    for d in frozenset(dependents):
        dependents |= transitive_dependents(d)
    return frozenset(dependents)
