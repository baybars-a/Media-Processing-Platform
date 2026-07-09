"""Processor registry: TaskName -> Processor (see contract.py).

Milestone 3: probe/transcode/thumbnail/extract_audio are real ffmpeg.
Milestone 4 replaces the remaining placeholders with Whisper and analysis.
"""

from media_platform.models.enums import TaskName
from media_platform.worker.processors import ffmpeg
from media_platform.worker.processors.contract import Processor
from media_platform.worker.processors.placeholder import make_placeholder

PROCESSORS: dict[TaskName, Processor] = {
    TaskName.PROBE: ffmpeg.probe,
    TaskName.TRANSCODE: ffmpeg.transcode,
    TaskName.THUMBNAIL: ffmpeg.thumbnail,
    TaskName.EXTRACT_AUDIO: ffmpeg.extract_audio,
    TaskName.TRANSCRIBE: make_placeholder(TaskName.TRANSCRIBE),
    TaskName.GENERATE_CAPTIONS: make_placeholder(TaskName.GENERATE_CAPTIONS),
    TaskName.DETECT_HIGHLIGHTS: make_placeholder(TaskName.DETECT_HIGHLIGHTS),
}
