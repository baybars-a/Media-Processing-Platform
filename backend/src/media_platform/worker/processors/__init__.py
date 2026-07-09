"""Processor registry: TaskName -> callable(task_row_id).

Processors are plain functions that know nothing about Celery or HTTP; they
receive the task row id and do the actual work. Milestone 2 ships placeholders;
Milestones 3-4 swap in ffmpeg/Whisper implementations behind the same contract.
"""

from collections.abc import Callable
from uuid import UUID

from media_platform.models.enums import TaskName
from media_platform.worker.processors.placeholder import make_placeholder

PROCESSORS: dict[TaskName, Callable[[UUID], None]] = {
    name: make_placeholder(name) for name in TaskName
}
