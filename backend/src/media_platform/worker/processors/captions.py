"""WebVTT caption generation from the transcript asset.

The transcript -> VTT conversion is a pure function so the formatting rules
(timestamps, cue numbering, empty transcripts) are unit-testable without any
pipeline running.
"""

import json
from typing import Any

from media_platform.models.enums import AssetKind
from media_platform.worker.processors.contract import (
    ProcessingFailedError,
    ProcessorInput,
    ProcessorResult,
    ProducedAsset,
)


def format_vtt_timestamp(seconds: float) -> str:
    """VTT requires HH:MM:SS.mmm with zero-padded fields."""
    if seconds < 0:
        seconds = 0.0
    total_ms = round(seconds * 1000)
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def transcript_to_vtt(transcript: dict[str, Any]) -> str:
    lines = ["WEBVTT", ""]
    cue = 0
    for segment in transcript.get("segments", []):
        text = str(segment.get("text", "")).strip()
        if not text:
            continue
        cue += 1
        start = format_vtt_timestamp(float(segment["start"]))
        end = format_vtt_timestamp(float(segment["end"]))
        lines += [str(cue), f"{start} --> {end}", text, ""]
    return "\n".join(lines)


def generate_captions(inp: ProcessorInput) -> ProcessorResult:
    transcript_path = inp.fetch_asset(AssetKind.TRANSCRIPT)
    if transcript_path is None:
        # The DAG dispatched us after transcribe SUCCEEDED, so its asset must
        # exist; a miss here is a broken invariant, not a silent video.
        raise ProcessingFailedError("transcript asset missing despite transcribe success")
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))

    dest = inp.workdir / "captions.vtt"
    vtt = transcript_to_vtt(transcript)
    dest.write_text(vtt, encoding="utf-8")
    cue_count = max(vtt.count("-->"), 0)
    return ProcessorResult(
        assets=(ProducedAsset(kind=AssetKind.CAPTIONS, path=dest, meta={"cues": cue_count}),)
    )
