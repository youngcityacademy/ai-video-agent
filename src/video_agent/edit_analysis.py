"""Transcript normalization, deterministic analysis and edit-decision generation.

Everything here is heuristic and evidence-based: no claim of semantic
understanding, no invented timestamps, nothing removed automatically.
"""

from __future__ import annotations

import difflib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SENTENCE_END = re.compile(r"[.!?][\"')\]]?\s*$")
WORD = re.compile(r"[A-Za-z0-9']+")
POTENTIAL_BOUNDARY_GAP = 0.4
SHORT_SEGMENT = 0.3
NEAR_DUPLICATE_RATIO = 0.9
NEAR_DUPLICATE_WORDS = 4
KEY_PHRASE_LIMIT = 5

STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "had", "has", "have", "he", "her", "his", "i", "if", "in", "is", "it",
    "its", "just", "me", "my", "no", "not", "of", "on", "or", "our", "she",
    "so", "than", "that", "the", "their", "them", "then", "there", "they",
    "this", "to", "up", "was", "we", "were", "what", "when", "where",
    "which", "who", "will", "with", "you", "your",
})


class EditAnalysisError(ValueError):
    """Raised when a transcript cannot be analyzed."""


@dataclass(frozen=True)
class NormalizedSegment:
    """One transcript segment in a consistent, referenceable form."""

    segment_id: str
    clip_index: int
    clip_id: str
    start: float
    end: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    flags: tuple[str, ...] = ()

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)

    def to_dict(self) -> dict[str, object]:
        return {
            "segment_id": self.segment_id,
            "clip_index": self.clip_index,
            "clip_id": self.clip_id,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "avg_logprob": self.avg_logprob,
            "no_speech_prob": self.no_speech_prob,
            "flags": list(self.flags),
        }


@dataclass(frozen=True)
class ClipTranscript:
    """Normalized transcript of one clip."""

    clip_index: int
    clip_id: str
    source_path: str
    duration: float | None
    status: str
    error: str | None
    warnings: tuple[str, ...]
    segments: tuple[NormalizedSegment, ...]
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class TranscriptDocument:
    """A whole M5 transcript report."""

    path: str
    job_id: str | None
    source_edl: str | None
    engine: dict[str, object]
    clips: tuple[ClipTranscript, ...]

    @property
    def segments(self) -> tuple[NormalizedSegment, ...]:
        return tuple(
            segment for clip in self.clips for segment in clip.segments
        )


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _normalize_segments(
    clip_index: int, clip_id: str, raw: list, clip_duration: float | None
) -> tuple[tuple[NormalizedSegment, ...], tuple[str, ...]]:
    segments: list[NormalizedSegment] = []
    problems: list[str] = []
    for index, entry in enumerate(raw):
        where = f"{clip_id} segment {index}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: not an object (ignored)")
            continue
        text = str(entry.get("text") or "").strip()
        start = _number(entry.get("start"))
        end = _number(entry.get("end"))
        if start is None or end is None:
            problems.append(f"{where}: invalid timestamps (ignored, nothing invented)")
            continue
        if start < 0 or end <= start:
            problems.append(
                f"{where}: timestamps {start}-{end} are negative or reversed (ignored)"
            )
            continue
        if clip_duration is not None and start > clip_duration + 0.001:
            problems.append(
                f"{where}: starts after the clip duration (ignored)"
            )
            continue
        if clip_duration is not None and end > clip_duration + 0.001:
            end = clip_duration
            problems.append(f"{where}: end clamped to the clip duration")
        if not text:
            problems.append(f"{where}: empty text (kept for review, not analyzed)")
            continue
        segments.append(
            NormalizedSegment(
                segment_id=f"{clip_id}/s{index:03d}",
                clip_index=clip_index,
                clip_id=clip_id,
                start=round(start, 3),
                end=round(end, 3),
                text=text,
                avg_logprob=_number(entry.get("avg_logprob")),
                no_speech_prob=_number(entry.get("no_speech_prob")),
                flags=tuple(str(flag) for flag in entry.get("flags") or ()),
            )
        )
    ordered = sorted(segments, key=lambda segment: (segment.start, segment.end))
    if [segment.segment_id for segment in ordered] != [segment.segment_id for segment in segments]:
        problems.append(f"{clip_id}: segments were out of order and have been sorted")
    return tuple(ordered), tuple(problems)


def load_transcript(path: str | Path) -> TranscriptDocument:
    """Load an M5 transcript JSON into normalized segments."""

    source = Path(path)
    if not source.is_file():
        raise EditAnalysisError(f"Transcript not found: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EditAnalysisError(f"Transcript is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise EditAnalysisError("Transcript must contain a JSON object.")
    clips = document.get("clips")
    if not isinstance(clips, list):
        raise EditAnalysisError("Transcript has no 'clips' list.")

    normalized = []
    for position, clip in enumerate(clips):
        if not isinstance(clip, dict):
            raise EditAnalysisError(f"Transcript clip {position} is not an object.")
        clip_index = clip.get("clip_index")
        if not isinstance(clip_index, int) or clip_index < 0:
            raise EditAnalysisError(f"Transcript clip {position} has no valid clip_index.")
        clip_id = str(clip.get("clip_id") or f"clip_{clip_index:03d}")
        duration = _number(clip.get("duration"))
        raw_segments = clip.get("segments")
        if raw_segments is None:
            raw_segments = []
        if not isinstance(raw_segments, list):
            raise EditAnalysisError(f"{clip_id}: 'segments' must be a list.")
        segments, problems = _normalize_segments(clip_index, clip_id, raw_segments, duration)
        warnings = tuple(str(item) for item in clip.get("warnings") or ())
        normalized.append(
            ClipTranscript(
                clip_index=clip_index,
                clip_id=clip_id,
                source_path=str(clip.get("source_path") or ""),
                duration=duration,
                status=str(clip.get("status") or "success"),
                error=clip.get("error"),
                warnings=warnings,
                segments=segments,
                problems=problems,
            )
        )
    engine = document.get("engine")
    return TranscriptDocument(
        path=str(source),
        job_id=document.get("job_id"),
        source_edl=document.get("source_edl"),
        engine=engine if isinstance(engine, dict) else {},
        clips=tuple(normalized),
    )


@dataclass(frozen=True)
class Finding:
    """One deterministic observation about the transcript."""

    category: str
    segment_ids: tuple[str, ...]
    start: float
    end: float
    explanation: str
    confidence: str  # high | medium | low
    recommended_action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category,
            "segment_ids": list(self.segment_ids),
            "start": self.start,
            "end": self.end,
            "explanation": self.explanation,
            "confidence": self.confidence,
            "recommended_action": self.recommended_action,
        }


def _text_key(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


def _find_sentence_boundaries(
    clips: tuple[ClipTranscript, ...],
) -> list[Finding]:
    findings = []
    for clip in clips:
        for position, segment in enumerate(clip.segments):
            following = clip.segments[position + 1] if position + 1 < len(clip.segments) else None
            if SENTENCE_END.search(segment.text):
                findings.append(
                    Finding(
                        category="sentence_boundary",
                        segment_ids=(segment.segment_id,),
                        start=segment.start,
                        end=segment.end,
                        explanation="Segment ends with sentence punctuation.",
                        confidence="high",
                        recommended_action="Safe place to split or cut.",
                    )
                )
            elif following is not None:
                gap = round(following.start - segment.end, 3)
                starts_upper = following.text[:1].isupper()
                if gap >= POTENTIAL_BOUNDARY_GAP or starts_upper:
                    findings.append(
                        Finding(
                            category="potential_sentence_boundary",
                            segment_ids=(segment.segment_id, following.segment_id),
                            start=segment.end,
                            end=following.start,
                            explanation=(
                                f"No ending punctuation, but gap={gap:.2f}s "
                                f"and next text starts uppercase={starts_upper}."
                            ),
                            confidence="low",
                            recommended_action="Review before splitting here.",
                        )
                    )
    return findings


def _find_repetitions(clips: tuple[ClipTranscript, ...]) -> list[Finding]:
    findings = []
    for clip in clips:
        segments = clip.segments
        exact: dict[str, list[NormalizedSegment]] = {}
        for segment in segments:
            key = _text_key(segment.text)
            if key:
                exact.setdefault(key, []).append(segment)
        for key, group in exact.items():
            if len(group) > 1:
                findings.append(
                    Finding(
                        category="repeated_content",
                        segment_ids=tuple(segment.segment_id for segment in group),
                        start=min(segment.start for segment in group),
                        end=max(segment.end for segment in group),
                        explanation=f"Exact repeated phrase ({len(group)}x): {key!r}.",
                        confidence="medium",
                        recommended_action="Review - repetition may be intentional.",
                    )
                )
        for first in range(len(segments)):
            for second in range(first + 1, len(segments)):
                left, right = segments[first], segments[second]
                left_words, right_words = left.text.split(), right.text.split()
                if min(len(left_words), len(right_words)) < NEAR_DUPLICATE_WORDS:
                    continue
                if _text_key(left.text) == _text_key(right.text):
                    continue
                ratio = difflib.SequenceMatcher(
                    None, _text_key(left.text), _text_key(right.text)
                ).ratio()
                if ratio >= NEAR_DUPLICATE_RATIO:
                    findings.append(
                        Finding(
                            category="similar_content",
                            segment_ids=(left.segment_id, right.segment_id),
                            start=left.start,
                            end=right.end,
                            explanation=f"Highly similar text (ratio {ratio:.2f}).",
                            confidence="low",
                            recommended_action="Review - the similarity may be coincidental.",
                        )
                    )
    return findings


def _find_gaps(
    clips: tuple[ClipTranscript, ...], gap_threshold: float
) -> list[Finding]:
    findings = []
    for clip in clips:
        for previous, following in zip(clip.segments, clip.segments[1:], strict=False):
            gap = round(following.start - previous.end, 3)
            if gap >= gap_threshold:
                findings.append(
                    Finding(
                        category="speech_gap",
                        segment_ids=(previous.segment_id, following.segment_id),
                        start=previous.end,
                        end=following.start,
                        explanation=f"Pause of {gap:.2f}s (threshold {gap_threshold:.2f}s).",
                        confidence="medium",
                        recommended_action="Review: natural pause or dead air.",
                    )
                )
    return findings


def _find_flagged(clips: tuple[ClipTranscript, ...]) -> list[Finding]:
    findings = []
    for clip in clips:
        for segment in clip.segments:
            if segment.flags:
                findings.append(
                    Finding(
                        category="flagged_segment",
                        segment_ids=(segment.segment_id,),
                        start=segment.start,
                        end=segment.end,
                        explanation=f"Engine flags: {', '.join(segment.flags)}.",
                        confidence="medium",
                        recommended_action="Review the recognized text before using it.",
                    )
                )
            if segment.duration < SHORT_SEGMENT:
                findings.append(
                    Finding(
                        category="short_segment",
                        segment_ids=(segment.segment_id,),
                        start=segment.start,
                        end=segment.end,
                        explanation=f"Unusually short segment ({segment.duration:.3f}s).",
                        confidence="low",
                        recommended_action="Review: may be a fragment.",
                    )
                )
        for problem in clip.problems:
            findings.append(
                Finding(
                    category="transcript_problem",
                    segment_ids=(),
                    start=0.0,
                    end=round(clip.duration or 0.0, 3),
                    explanation=problem,
                    confidence="low",
                    recommended_action="Inspect the source transcript entry.",
                )
            )
        for warning in clip.warnings:
            findings.append(
                Finding(
                    category="transcript_warning",
                    segment_ids=(),
                    start=0.0,
                    end=round(clip.duration or 0.0, 3),
                    explanation=f"Transcription warning: {warning}",
                    confidence="low",
                    recommended_action="Inspect the source transcript entry.",
                )
            )
    return findings


def _find_key_phrases(clips: tuple[ClipTranscript, ...]) -> list[Finding]:
    locations: dict[str, list[NormalizedSegment]] = {}
    counts: Counter[str] = Counter()
    for clip in clips:
        for segment in clip.segments:
            tokens = [
                token.lower()
                for token in WORD.findall(segment.text)
                if token.lower() not in STOPWORDS and len(token) > 2
            ]
            for first, second in zip(tokens, tokens[1:], strict=False):
                phrase = f"{first} {second}"
                counts[phrase] += 1
                locations.setdefault(phrase, []).append(segment)
    findings: list[Finding] = []
    for phrase, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if count < 2 or len(findings) >= KEY_PHRASE_LIMIT:
            break
        group = locations[phrase]
        findings.append(
            Finding(
                category="key_phrase",
                segment_ids=tuple(segment.segment_id for segment in group),
                start=min(segment.start for segment in group),
                end=max(segment.end for segment in group),
                explanation=f"Frequent phrase ({count}x): {phrase!r}.",
                confidence="low",
                recommended_action=(
                    "Heuristic keyword only - not verified meaning. "
                    "Consider keeping these sections."
                ),
            )
        )
    return findings


def analyze_transcript(
    document: TranscriptDocument, *, gap_threshold: float = 2.0
) -> tuple[list[Finding], dict[str, object]]:
    """Run every deterministic analysis pass and return findings + summary."""

    if gap_threshold <= 0:
        raise EditAnalysisError("gap_threshold must be positive.")
    findings = [
        *_find_sentence_boundaries(document.clips),
        *_find_repetitions(document.clips),
        *_find_gaps(document.clips, gap_threshold),
        *_find_flagged(document.clips),
        *_find_key_phrases(document.clips),
    ]
    findings.sort(key=lambda finding: (finding.start, finding.end, finding.category))
    categories: Counter[str] = Counter(finding.category for finding in findings)
    summary = {
        "clips": len(document.clips),
        "segments": len(document.segments),
        "total_segment_seconds": round(
            sum(segment.duration for segment in document.segments), 3
        ),
        "findings": dict(sorted(categories.items())),
        "gap_threshold_seconds": gap_threshold,
    }
    return findings, summary


@dataclass(frozen=True)
class PlannedDecision:
    """A proposed edit before it receives an ID and approval state."""

    decision_type: str
    clip_index: int | None
    start: float
    end: float
    segment_ids: tuple[str, ...]
    reason: str
    evidence: tuple[str, ...]
    confidence: str
    changes_timeline: bool


_DECISION_TYPES = {
    "sentence_boundary": "split_point",
    "potential_sentence_boundary": "review_boundary",
    "repeated_content": "review_repetition",
    "similar_content": "review_repetition",
    "speech_gap": "trim_pause_candidate",
    "flagged_segment": "review_flagged",
    "short_segment": "review_flagged",
    "key_phrase": "keep_section",
    "transcript_problem": "review_transcript",
    "transcript_warning": "review_transcript",
}

PAUSE_KEEP_SECONDS = 0.5


def generate_decisions(
    document: TranscriptDocument, findings: list[Finding]
) -> list[PlannedDecision]:
    """Turn findings into proposed edit decisions (never automatic removals)."""

    by_id = {segment.segment_id: segment for segment in document.segments}
    proposals: list[PlannedDecision] = []

    first_segment = document.segments[0] if document.segments else None
    if first_segment is not None:
        proposals.append(
            PlannedDecision(
                decision_type="opening_candidate",
                clip_index=first_segment.clip_index,
                start=first_segment.start,
                end=first_segment.end,
                segment_ids=(first_segment.segment_id,),
                reason="First transcribed segment - potential opening.",
                evidence=(f"{first_segment.segment_id}: {first_segment.text!r}",),
                confidence="medium",
                changes_timeline=False,
            )
        )

    for finding in findings:
        decision_type = _DECISION_TYPES.get(finding.category)
        if decision_type is None:
            continue
        evidence = tuple(
            f"{segment_id}: {by_id[segment_id].text!r}"
            for segment_id in finding.segment_ids
            if segment_id in by_id
        ) or (finding.explanation,)
        start, end = finding.start, finding.end
        if finding.category == "speech_gap":
            start, end = round(start + PAUSE_KEEP_SECONDS, 3), round(end, 3)
        elif decision_type == "review_boundary" and finding.segment_ids:
            # A potential boundary between contiguous segments has no gap;
            # anchor the decision on the segment it refers to instead of
            # emitting an empty range that fails validation.
            anchor = by_id.get(finding.segment_ids[0])
            if anchor is not None:
                start, end = anchor.start, anchor.end
        proposals.append(
            PlannedDecision(
                decision_type=decision_type,
                clip_index=by_id[finding.segment_ids[0]].clip_index
                if finding.segment_ids and finding.segment_ids[0] in by_id
                else None,
                start=start,
                end=end,
                segment_ids=finding.segment_ids,
                reason=finding.explanation,
                evidence=evidence,
                confidence=finding.confidence,
                changes_timeline=decision_type == "trim_pause_candidate",
            )
        )

    proposals.sort(
        key=lambda proposal: (
            proposal.start,
            proposal.end,
            proposal.decision_type,
            proposal.segment_ids,
        )
    )
    return proposals
