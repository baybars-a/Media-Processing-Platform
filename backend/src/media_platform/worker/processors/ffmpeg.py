"""ffmpeg/ffprobe processors: probe, transcode, thumbnail, extract_audio.

Command construction is separated from execution so the exact arguments are
unit-testable without media files. All input is treated as untrusted (ADR-0003):
probe runs first in the DAG and anything ffprobe rejects fails the job
permanently and cleanly.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

from media_platform.core.config import get_settings
from media_platform.core.logging import get_logger
from media_platform.models.enums import AssetKind
from media_platform.services.exceptions import TransientTaskError
from media_platform.worker.processors.contract import (
    ProcessingFailedError,
    ProcessorInput,
    ProcessorResult,
    ProducedAsset,
)

logger = get_logger(__name__)

# -- command builders (pure) ---------------------------------------------------


def probe_cmd(src: Path) -> list[str]:
    return [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(src),
    ]  # fmt: skip


def transcode_cmd(src: Path, dst: Path) -> list[str]:
    return [
        "ffmpeg", "-y",
        "-i", str(src),
        # -2: width divisible by 2 (libx264 requirement), aspect preserved.
        "-vf", "scale=-2:min(720\\,ih)",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        # moov atom up front so browsers can start playback while downloading.
        "-movflags", "+faststart",
        str(dst),
    ]  # fmt: skip


def thumbnail_cmd(src: Path, dst: Path, *, at_seconds: float) -> list[str]:
    return [
        "ffmpeg", "-y",
        "-ss", f"{at_seconds:.3f}",
        "-i", str(src),
        "-frames:v", "1",
        "-vf", "scale=640:-2",
        str(dst),
    ]  # fmt: skip


def extract_audio_cmd(src: Path, dst: Path) -> list[str]:
    # 16 kHz mono PCM: exactly what Whisper expects in Milestone 4.
    return [
        "ffmpeg", "-y",
        "-i", str(src),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        str(dst),
    ]  # fmt: skip


def parse_probe_output(raw: str) -> dict[str, Any]:
    """Extract duration and stream facts from ffprobe JSON.

    Raises ProcessingFailedError for structurally broken media: no parseable
    JSON, no video stream, or no positive duration.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProcessingFailedError(f"ffprobe produced unparseable output: {exc}") from exc

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ProcessingFailedError("file contains no video stream")

    try:
        duration = float(data.get("format", {}).get("duration", 0))
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ProcessingFailedError("file has no positive duration")

    return {
        "duration_seconds": duration,
        "video_codec": video.get("codec_name"),
        "width": video.get("width"),
        "height": video.get("height"),
        "audio_codec": audio.get("codec_name") if audio else None,
        "has_audio": audio is not None,
        "container": data.get("format", {}).get("format_name"),
    }


# -- execution -----------------------------------------------------------------


def _run_tool(cmd: list[str]) -> str:
    """Run ffmpeg/ffprobe. Nonzero exit on our media = permanent failure;
    inability to launch the binary = infrastructure problem = transient."""
    timeout = get_settings().ffmpeg_timeout_seconds
    try:
        result = subprocess.run(  # noqa: S603 - args are built internally, never from user input
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise TransientTaskError(f"{cmd[0]} binary not found on this worker") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProcessingFailedError(f"{cmd[0]} exceeded {timeout}s") from exc
    if result.returncode != 0:
        stderr_tail = (result.stderr or "").strip()[-500:]
        raise ProcessingFailedError(f"{cmd[0]} failed (exit {result.returncode}): {stderr_tail}")
    return result.stdout


def probe(inp: ProcessorInput) -> ProcessorResult:
    meta = parse_probe_output(_run_tool(probe_cmd(inp.raw_file())))
    logger.info("probe_ok", **meta)
    return ProcessorResult(video_duration_seconds=meta["duration_seconds"])


def transcode(inp: ProcessorInput) -> ProcessorResult:
    dst = inp.workdir / "compressed.mp4"
    _run_tool(transcode_cmd(inp.raw_file(), dst))
    return ProcessorResult(
        assets=(
            ProducedAsset(
                kind=AssetKind.COMPRESSED_VIDEO,
                path=dst,
                meta={"codec": "h264", "max_height": 720, "crf": 23},
            ),
        )
    )


def thumbnail(inp: ProcessorInput) -> ProcessorResult:
    src = inp.raw_file()
    dst = inp.workdir / "thumbnail.jpg"
    # 10% in, capped at 5s: skips black intro frames without a second probe
    # for short clips.
    meta = parse_probe_output(_run_tool(probe_cmd(src)))
    at = min(meta["duration_seconds"] * 0.10, 5.0)
    _run_tool(thumbnail_cmd(src, dst, at_seconds=at))
    return ProcessorResult(
        assets=(
            ProducedAsset(
                kind=AssetKind.THUMBNAIL, path=dst, meta={"width": 640, "at_seconds": round(at, 3)}
            ),
        )
    )


def extract_audio(inp: ProcessorInput) -> ProcessorResult:
    src = inp.raw_file()
    probe_meta = parse_probe_output(_run_tool(probe_cmd(src)))
    if not probe_meta["has_audio"]:
        # Legitimate silent video: produce no audio asset; Milestone 4's
        # transcribe treats a missing audio asset as an empty transcript.
        logger.info("extract_audio_skipped_no_audio_stream")
        return ProcessorResult()
    dst = inp.workdir / "audio.wav"
    _run_tool(extract_audio_cmd(src, dst))
    return ProcessorResult(
        assets=(
            ProducedAsset(
                kind=AssetKind.AUDIO, path=dst, meta={"sample_rate": 16000, "channels": 1}
            ),
        )
    )
