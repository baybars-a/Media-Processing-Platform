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

from media_platform.core.tracing import get_tracer
from media_platform.models.enums import AssetKind
from media_platform.storage import keys
from media_platform.storage.object_storage import ObjectStorage

_tracer = get_tracer(__name__)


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
        """Download the original upload once, on first request.

        Traced separately from the processing itself: for a large upload this
        transfer can dominate a stage, and "the video was slow to fetch" and
        "ffmpeg was slow" call for completely different responses.
        """
        if self._raw_path is None:
            dest = self.workdir / f"raw{Path(self.raw_key).suffix}"
            with _tracer.start_as_current_span("storage.download") as span:
                span.set_attribute("media_platform.storage_key", self.raw_key)
                self.storage.download_file(key=self.raw_key, dest=str(dest))
                span.set_attribute("media_platform.size_bytes", dest.stat().st_size)
            self._raw_path = dest
        return self._raw_path

    def fetch_asset(self, kind: AssetKind) -> Path | None:
        """Download a sibling task's output, or None if it was never produced
        (e.g. no audio asset for a silent video).

        Works via deterministic keys (storage/keys.py), not database reads —
        processors stay DB-free, and the DAG guarantees the producing task
        already succeeded before this one was dispatched.
        """
        key = keys.asset_key(self.video_id, kind)
        if self.storage.head(key) is None:
            return None
        dest = self.workdir / Path(key).name
        self.storage.download_file(key=key, dest=str(dest))
        return dest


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
