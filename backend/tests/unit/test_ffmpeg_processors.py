"""Command construction and ffprobe parsing are pure functions — tested here
without touching a media file. Actual ffmpeg execution is covered by the
integration suite with real fixture videos."""

import json
from pathlib import Path

import pytest

from media_platform.worker.processors import ffmpeg
from media_platform.worker.processors.contract import ProcessingFailedError

SRC = Path("in.mp4")
DST = Path("out.mp4")


class TestCommandBuilders:
    def test_probe_asks_for_json_format_and_streams(self) -> None:
        cmd = ffmpeg.probe_cmd(SRC)
        assert cmd[0] == "ffprobe"
        assert "-show_format" in cmd and "-show_streams" in cmd
        assert "json" in cmd

    def test_transcode_targets_h264_720p_faststart(self) -> None:
        cmd = ffmpeg.transcode_cmd(SRC, DST)
        assert cmd[0] == "ffmpeg"
        assert "libx264" in cmd
        assert any("720" in arg for arg in cmd)
        assert "+faststart" in cmd
        assert cmd[-1] == str(DST)

    def test_thumbnail_seeks_before_input_and_takes_one_frame(self) -> None:
        cmd = ffmpeg.thumbnail_cmd(SRC, Path("thumb.jpg"), at_seconds=1.5)
        # -ss before -i is the fast seek; order matters.
        assert cmd.index("-ss") < cmd.index("-i")
        assert cmd[cmd.index("-frames:v") + 1] == "1"

    def test_extract_audio_is_whisper_ready(self) -> None:
        cmd = ffmpeg.extract_audio_cmd(SRC, Path("audio.wav"))
        assert cmd[cmd.index("-ar") + 1] == "16000"
        assert cmd[cmd.index("-ac") + 1] == "1"
        assert "-vn" in cmd


def probe_json(*, streams: list[dict], duration: str | None = "12.5") -> str:
    fmt: dict = {"format_name": "mov,mp4"}
    if duration is not None:
        fmt["duration"] = duration
    return json.dumps({"streams": streams, "format": fmt})


VIDEO_STREAM = {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}
AUDIO_STREAM = {"codec_type": "audio", "codec_name": "aac"}


class TestParseProbeOutput:
    def test_happy_path(self) -> None:
        meta = ffmpeg.parse_probe_output(probe_json(streams=[VIDEO_STREAM, AUDIO_STREAM]))
        assert meta["duration_seconds"] == 12.5
        assert meta["video_codec"] == "h264"
        assert meta["width"] == 1920
        assert meta["has_audio"] is True

    def test_silent_video_is_valid(self) -> None:
        meta = ffmpeg.parse_probe_output(probe_json(streams=[VIDEO_STREAM]))
        assert meta["has_audio"] is False

    def test_no_video_stream_is_permanent_failure(self) -> None:
        with pytest.raises(ProcessingFailedError, match="no video stream"):
            ffmpeg.parse_probe_output(probe_json(streams=[AUDIO_STREAM]))

    def test_missing_duration_is_permanent_failure(self) -> None:
        with pytest.raises(ProcessingFailedError, match="duration"):
            ffmpeg.parse_probe_output(probe_json(streams=[VIDEO_STREAM], duration=None))

    def test_garbage_output_is_permanent_failure(self) -> None:
        with pytest.raises(ProcessingFailedError, match="unparseable"):
            ffmpeg.parse_probe_output("not json at all")
