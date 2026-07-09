"""Milestone 2 placeholder processors: prove the distributed machinery
(routing, state transitions, DAG dispatch, retries) without real media work."""

import time
from collections.abc import Callable
from uuid import UUID

from media_platform.models.enums import TaskName

_SIMULATED_SECONDS = 0.5


def make_placeholder(name: TaskName) -> Callable[[UUID], None]:
    def process(task_row_id: UUID) -> None:
        time.sleep(_SIMULATED_SECONDS)

    process.__name__ = f"placeholder_{name.value}"
    return process
