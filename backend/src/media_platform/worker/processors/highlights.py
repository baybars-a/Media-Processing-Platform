"""Heuristic highlight detection over the transcript.

Deliberately NOT a trained model (roadmap: heuristics first, swappable later
behind the same processor contract). Each transcript segment is scored on
transparent signals; high-scoring adjacent segments are merged into windows,
clamped to a sane clip length, and the top windows become highlights.json:

    [{"start": ..., "end": ..., "score": ..., "text": ..., "reasons": [...]}]

Every function below is pure — the unit tests exercise the whole algorithm
with synthetic transcripts.
"""

import json
from dataclasses import dataclass
from typing import Any

from media_platform.models.enums import AssetKind
from media_platform.worker.processors.contract import (
    ProcessingFailedError,
    ProcessorInput,
    ProcessorResult,
    ProducedAsset,
)

# Signal weights: speech density is the strongest cue, punctuation energy and
# emphasis vocabulary refine it.
WEIGHT_DENSITY = 0.5
WEIGHT_PUNCTUATION = 0.3
WEIGHT_KEYWORDS = 0.2

EMPHASIS_KEYWORDS = frozenset(
    {
        "amazing", "incredible", "unbelievable", "important", "key", "critical",
        "remember", "crucial", "breakthrough", "wow", "finally", "best", "worst",
        "never", "always", "secret", "warning", "huge", "massive", "insane",
    }
)  # fmt: skip

MERGE_GAP_SECONDS = 2.0
MIN_CLIP_SECONDS = 3.0
MAX_CLIP_SECONDS = 30.0
MAX_HIGHLIGHTS = 5
SCORE_THRESHOLD = 0.25


@dataclass(frozen=True)
class ScoredSegment:
    start: float
    end: float
    text: str
    score: float
    reasons: tuple[str, ...]


def score_segment(segment: dict[str, Any]) -> ScoredSegment:
    text = str(segment.get("text", "")).strip()
    start, end = float(segment["start"]), float(segment["end"])
    duration = max(end - start, 0.1)
    words = text.split()

    # Speech density: 3+ words/sec reads as energetic delivery.
    density = min(len(words) / duration / 3.0, 1.0)
    # Punctuation energy: exclamations and questions.
    punct = min((text.count("!") + text.count("?")) / 2.0, 1.0)
    # Emphasis vocabulary.
    lowered = {w.strip(".,!?\"'").lower() for w in words}
    keyword_hits = lowered & EMPHASIS_KEYWORDS
    keywords = min(len(keyword_hits) / 2.0, 1.0)

    score = WEIGHT_DENSITY * density + WEIGHT_PUNCTUATION * punct + WEIGHT_KEYWORDS * keywords
    reasons = []
    if density >= 0.5:
        reasons.append("dense_speech")
    if punct > 0:
        reasons.append("exclamation_or_question")
    if keyword_hits:
        reasons.append(f"keywords:{','.join(sorted(keyword_hits))}")
    return ScoredSegment(
        start=start, end=end, text=text, score=round(score, 4), reasons=tuple(reasons)
    )


def merge_windows(segments: list[ScoredSegment]) -> list[ScoredSegment]:
    """Merge scoring segments separated by < MERGE_GAP_SECONDS into windows;
    a window's score is its best member's score."""
    merged: list[ScoredSegment] = []
    for seg in sorted(segments, key=lambda s: s.start):
        if merged and seg.start - merged[-1].end <= MERGE_GAP_SECONDS:
            prev = merged[-1]
            merged[-1] = ScoredSegment(
                start=prev.start,
                end=max(prev.end, seg.end),
                text=f"{prev.text} {seg.text}".strip(),
                score=max(prev.score, seg.score),
                reasons=tuple(dict.fromkeys(prev.reasons + seg.reasons)),
            )
        else:
            merged.append(seg)
    return merged


def clamp_window(window: ScoredSegment) -> ScoredSegment | None:
    """Enforce clip-length bounds: pad too-short windows, trim too-long ones."""
    duration = window.end - window.start
    if duration < MIN_CLIP_SECONDS:
        pad = (MIN_CLIP_SECONDS - duration) / 2
        return ScoredSegment(
            start=max(window.start - pad, 0.0),
            end=window.end + pad,
            text=window.text,
            score=window.score,
            reasons=window.reasons,
        )
    if duration > MAX_CLIP_SECONDS:
        return ScoredSegment(
            start=window.start,
            end=window.start + MAX_CLIP_SECONDS,
            text=window.text,
            score=window.score,
            reasons=window.reasons,
        )
    return window


def detect(transcript: dict[str, Any]) -> list[dict[str, Any]]:
    scored = [score_segment(s) for s in transcript.get("segments", [])]
    interesting = [s for s in scored if s.score >= SCORE_THRESHOLD]
    windows = [clamped for w in merge_windows(interesting) if (clamped := clamp_window(w))]
    top = sorted(windows, key=lambda w: w.score, reverse=True)[:MAX_HIGHLIGHTS]
    return [
        {
            "start": round(w.start, 3),
            "end": round(w.end, 3),
            "score": w.score,
            "text": w.text,
            "reasons": list(w.reasons),
        }
        for w in sorted(top, key=lambda w: w.start)
    ]


def detect_highlights(inp: ProcessorInput) -> ProcessorResult:
    transcript_path = inp.fetch_asset(AssetKind.TRANSCRIPT)
    if transcript_path is None:
        raise ProcessingFailedError("transcript asset missing despite transcribe success")
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))

    highlights = detect(transcript)
    dest = inp.workdir / "highlights.json"
    dest.write_text(json.dumps(highlights, ensure_ascii=False, indent=2), encoding="utf-8")
    return ProcessorResult(
        assets=(
            ProducedAsset(kind=AssetKind.HIGHLIGHTS, path=dest, meta={"count": len(highlights)}),
        )
    )
