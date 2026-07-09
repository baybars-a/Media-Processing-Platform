"""The processor contract.

A processor is the pure "work" part of a task: files in, files out. It
receives a scratch directory and lazy access to the raw upload, and returns
what it produced. It never touches the database or Celery — the task runner
owns downloading inputs, uploading outputs, asset rows, and state transitions.
This is the seam Milestone 4 slots Whisper into without touching the runner.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from media_platform.models.enums import AssetKind
from media_platform.storage.object_storage import ObjectStorage


class ProcessingFailedError(Exception):
    """Permanent processing failure (corrupt input, no video stream, ffmpeg
    error). Never retried — retrying a corrupt file wastes worker-minutes."""


@dataclass
class ProcessorInput:
    video_id: UUID
    raw_key: str
    content_type: str
    workdir: Path
    storage: ObjectStorage
    _raw_path: Path | None = None

    def raw_file(self) -> Path:
        """Download the original upload once, on first request."""
        if self._raw_path is None:
            dest = self.workdir / f"raw{Path(self.raw_key).suffix}"
            self.storage.download_file(key=self.raw_key, dest=str(dest))
            self._raw_path = dest
        return self._raw_path


@dataclass(frozen=True)
class ProducedAsset:
    kind: AssetKind
    path: Path
    meta: dict[str, Any]


@dataclass(frozen=True)
class ProcessorResult:
    assets: tuple[ProducedAsset, ...] = ()
    # Set by probe; the runner persists it onto the video row.
    video_duration_seconds: float | None = None


Processor = Callable[[ProcessorInput], ProcessorResult]
