from media_platform.worker.processors import highlights


def seg(start: float, end: float, text: str) -> dict:
    return {"start": start, "end": end, "text": text}


class TestScoring:
    def test_energetic_keyword_segment_scores_high(self) -> None:
        scored = highlights.score_segment(
            seg(0, 3, "This is absolutely amazing! An incredible breakthrough!")
        )
        assert scored.score > 0.5
        assert "exclamation_or_question" in scored.reasons
        assert any(r.startswith("keywords:") for r in scored.reasons)

    def test_sparse_mumbling_scores_low(self) -> None:
        scored = highlights.score_segment(seg(0, 10, "so um yeah"))
        assert scored.score < highlights.SCORE_THRESHOLD

    def test_reasons_are_transparent(self) -> None:
        scored = highlights.score_segment(seg(0, 2, "Remember this key point!"))
        assert "keywords:key,remember" in scored.reasons


class TestWindowing:
    def test_adjacent_hot_segments_merge(self) -> None:
        scored = [
            highlights.score_segment(seg(0, 3, "Amazing! Incredible! Wow! What a moment!")),
            highlights.score_segment(seg(4, 7, "The best breakthrough! Never seen it!")),
        ]
        merged = highlights.merge_windows(scored)
        assert len(merged) == 1
        assert merged[0].start == 0 and merged[0].end == 7

    def test_distant_segments_stay_separate(self) -> None:
        scored = [
            highlights.score_segment(seg(0, 3, "Amazing! Wow!")),
            highlights.score_segment(seg(20, 23, "Incredible! Huge!")),
        ]
        assert len(highlights.merge_windows(scored)) == 2

    def test_short_window_padded_to_min_clip(self) -> None:
        w = highlights.clamp_window(
            highlights.ScoredSegment(start=10, end=11, text="x", score=1.0, reasons=())
        )
        assert w is not None
        assert w.end - w.start >= highlights.MIN_CLIP_SECONDS

    def test_long_window_trimmed_to_max_clip(self) -> None:
        w = highlights.clamp_window(
            highlights.ScoredSegment(start=0, end=120, text="x", score=1.0, reasons=())
        )
        assert w is not None
        assert w.end - w.start == highlights.MAX_CLIP_SECONDS


class TestDetect:
    def test_empty_transcript_yields_no_highlights(self) -> None:
        assert highlights.detect({"segments": []}) == []

    def test_picks_hot_moments_and_orders_by_time(self) -> None:
        transcript = {
            "segments": [
                seg(0, 5, "so um yeah we are just talking slowly here nothing much"),
                seg(10, 13, "This is amazing! An incredible breakthrough! Wow!"),
                seg(30, 33, "and now back to the boring part of it"),
                seg(50, 53, "Remember this critical warning! Huge news! The best!"),
            ]
        }
        result = highlights.detect(transcript)
        assert 1 <= len(result) <= highlights.MAX_HIGHLIGHTS
        starts = [h["start"] for h in result]
        assert starts == sorted(starts)  # time-ordered output
        texts = " ".join(h["text"] for h in result)
        assert "amazing" in texts.lower()
        assert all(h["score"] >= highlights.SCORE_THRESHOLD for h in result)
        assert all(h["reasons"] for h in result)

    def test_caps_at_max_highlights(self) -> None:
        transcript = {
            "segments": [
                seg(i * 40, i * 40 + 3, "Amazing! Incredible! Wow! The best breakthrough ever!")
                for i in range(10)
            ]
        }
        assert len(highlights.detect(transcript)) == highlights.MAX_HIGHLIGHTS
