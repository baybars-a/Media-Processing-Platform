"""Placeholder processors for pipeline stages not yet implemented (Milestone 4:
transcribe, generate_captions, detect_highlights). They sleep briefly so the
distributed machinery stays observable in demos."""

import time
from collections.abc import Callable

from media_platform.core.config import get_settings
from media_platform.models.enums import TaskName
from media_platform.worker.processors.contract import ProcessorInput, ProcessorResult


def make_placeholder(name: TaskName) -> Callable[[ProcessorInput], ProcessorResult]:
    def process(inp: ProcessorInput) -> ProcessorResult:
        time.sleep(get_settings().placeholder_seconds)
        return ProcessorResult()

    process.__name__ = f"placeholder_{name.value}"
    return process
