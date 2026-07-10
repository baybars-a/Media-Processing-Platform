import pytest

from media_platform.worker.processors.captions import format_vtt_timestamp, transcript_to_vtt


class TestTimestampFormat:
    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [
            (0.0, "00:00:00.000"),
            (1.5, "00:00:01.500"),
            (61.25, "00:01:01.250"),
            (3661.007, "01:01:01.007"),
            (-2.0, "00:00:00.000"),  # clamped, never negative
        ],
    )
    def test_formats(self, seconds: float, expected: str) -> None:
        assert format_vtt_timestamp(seconds) == expected


class TestTranscriptToVtt:
    def test_renders_cues_in_order(self) -> None:
        vtt = transcript_to_vtt(
            {
                "segments": [
                    {"start": 0.0, "end": 2.5, "text": "Hello world."},
                    {"start": 2.5, "end": 5.0, "text": "Second cue!"},
                ]
            }
        )
        lines = vtt.splitlines()
        assert lines[0] == "WEBVTT"
        assert "00:00:00.000 --> 00:00:02.500" in vtt
        assert "00:00:02.500 --> 00:00:05.000" in vtt
        assert vtt.index("Hello world.") < vtt.index("Second cue!")

    def test_empty_transcript_is_valid_vtt(self) -> None:
        vtt = transcript_to_vtt({"segments": []})
        assert vtt.startswith("WEBVTT")
        assert "-->" not in vtt

    def test_blank_segments_are_skipped_without_gaps_in_numbering(self) -> None:
        vtt = transcript_to_vtt(
            {
                "segments": [
                    {"start": 0.0, "end": 1.0, "text": "  "},
                    {"start": 1.0, "end": 2.0, "text": "Real text"},
                ]
            }
        )
        assert vtt.count("-->") == 1
        assert "\n1\n" in vtt  # the surviving cue is numbered 1, not 2
