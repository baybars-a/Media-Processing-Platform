"""Whisper transcription (faster-whisper / CTranslate2).

Production-integration notes, not research:
- The model is loaded lazily ONCE per worker process and reused across tasks —
  per-task loading would dominate latency. Memory is bounded by running the
  transcription queue at low concurrency (compose: --concurrency=1).
- Input is the 16 kHz mono WAV that extract_audio produced for exactly this
  purpose; a silent video has no audio asset and yields an empty transcript —
  a successful outcome, not a failure.
- vad_filter=True keeps Whisper from hallucinating text over non-speech audio.

The transcript JSON is the contract consumed by captions and highlights:
{language, language_probability, duration_seconds, text,
 segments: [{start, end, text}]}
"""

import json
import threading
from typing import Any

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger
from media_platform.models.enums import AssetKind
from media_platform.worker.processors.contract import (
    ProcessorInput,
    ProcessorResult,
    ProducedAsset,
)

logger = get_logger(__name__)

_model: Any = None
_model_lock = threading.Lock()

EMPTY_TRANSCRIPT: dict[str, Any] = {
    "language": None,
    "language_probability": None,
    "duration_seconds": 0.0,
    "text": "",
    "segments": [],
}


def _get_model() -> Any:
    """Process-wide singleton; thread-safe for the threads worker pool."""
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from faster_whisper import WhisperModel  # heavy import kept lazy

                settings = get_settings()
                logger.info(
                    "loading_whisper_model",
                    model=settings.whisper_model_size,
                    device=settings.whisper_device,
                    compute_type=settings.whisper_compute_type,
                )
                _model = WhisperModel(
                    settings.whisper_model_size,
                    device=settings.whisper_device,
                    compute_type=settings.whisper_compute_type,
                )
    return _model


def transcribe(inp: ProcessorInput) -> ProcessorResult:
    audio = inp.fetch_asset(AssetKind.AUDIO)
    if audio is None:
        logger.info("transcribe_no_audio_asset_empty_transcript")
        transcript = EMPTY_TRANSCRIPT
    else:
        segments_iter, info = _get_model().transcribe(str(audio), vad_filter=True, beam_size=5)
        segments = [
            {"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()}
            for s in segments_iter
        ]
        transcript = {
            "language": info.language,
            "language_probability": round(info.language_probability, 4),
            "duration_seconds": round(info.duration, 3),
            "text": " ".join(s["text"] for s in segments),
            "segments": segments,
        }
        logger.info(
            "transcribe_ok",
            language=info.language,
            segments=len(segments),
            audio_seconds=round(info.duration, 1),
        )

    dest = inp.workdir / "transcript.json"
    dest.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    return ProcessorResult(
        assets=(
            ProducedAsset(
                kind=AssetKind.TRANSCRIPT,
                path=dest,
                meta={
                    "language": transcript["language"],
                    "segments": len(transcript["segments"]),
                },
            ),
        )
    )
