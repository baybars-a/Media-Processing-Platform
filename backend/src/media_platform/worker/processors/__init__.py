"""Processor registry: TaskName -> Processor (see contract.py).

All seven pipeline stages are real as of Milestone 4: ffmpeg for media,
faster-whisper for transcription, pure-function captioning and heuristic
highlight detection over the transcript.
"""

from media_platform.models.enums import TaskName
from media_platform.worker.processors import captions, ffmpeg, highlights, transcription
from media_platform.worker.processors.contract import Processor

PROCESSORS: dict[TaskName, Processor] = {
    TaskName.PROBE: ffmpeg.probe,
    TaskName.TRANSCODE: ffmpeg.transcode,
    TaskName.THUMBNAIL: ffmpeg.thumbnail,
    TaskName.EXTRACT_AUDIO: ffmpeg.extract_audio,
    TaskName.TRANSCRIBE: transcription.transcribe,
    TaskName.GENERATE_CAPTIONS: captions.generate_captions,
    TaskName.DETECT_HIGHLIGHTS: highlights.detect_highlights,
}
