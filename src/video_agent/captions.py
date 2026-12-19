"""Map clip-relative transcripts onto the assembled timeline and render captions.

The M4 assembly report is the source of truth for clip order and durations:
caption time = clip offset in the final video + clip-relative segment time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

MIN_CUE_SECONDS = 0.05
MAX_LINE_CHARS = 42
MAX_LINES = 2
MIN_CUE_DURATION = 1.0
MIN_REFINED_CUE = 0.2


class CaptionError(ValueError):
    """Raised when transcripts or assembly reports cannot be used."""


@dataclass(frozen=True)
class ClipTiming:
    """Where one clip sits inside the final assembled video."""

    position: int
    clip_index: int
    offset: float
    duration: float


@dataclass(frozen=True)
class TimelineCue:
    """One caption cue on the final timeline, in seconds."""

    index: int
    start: float
    end: float
    text: str
    clip_index: int

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "clip_index": self.clip_index,
        }


def _read_json(path: str | Path, what: str) -> dict:
    source = Path(path)
    if not source.is_file():
        raise CaptionError(f"{what} not found: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaptionError(f"{what} is not readable JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise CaptionError(f"{what} must contain a JSON object.")
    return document


def load_transcript(path: str | Path) -> dict:
    """Load a transcript document produced by the transcribe command."""

    document = _read_json(path, "Transcript")
    clips = document.get("clips")
    if not isinstance(clips, list):
        raise CaptionError("Transcript has no 'clips' list.")
    return document


def load_assembly_timings(
    path: str | Path,
) -> tuple[list[ClipTiming], float | None]:
    """Read the M4 assembly report into ordered clip offsets."""

    document = _read_json(path, "Assembly report")
    entries = document.get("clips")
    if not isinstance(entries, list) or not entries:
        raise CaptionError("Assembly report has no 'clips' entries.")

    final_output = document.get("final_output")
    final_duration = None
    if isinstance(final_output, dict) and final_output.get("duration_seconds"):
        try:
            final_duration = float(final_output["duration_seconds"])
        except (TypeError, ValueError):
            raise CaptionError("Assembly report final duration is invalid.") from None

    ordered = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise CaptionError("Assembly report clip entry is not an object.")
        try:
            position = int(entry["position"])
            clip_index = int(entry["clip_index"])
            duration = float(entry["normalized_duration_seconds"])
        except (KeyError, TypeError, ValueError):
            raise CaptionError(
                "Assembly report clip entry needs position, clip_index and "
                "normalized_duration_seconds."
            ) from None
        if duration <= 0:
            raise CaptionError(f"Assembly report clip {clip_index} has no duration.")
        ordered.append((position, clip_index, duration))

    seen_positions: set[int] = set()
    seen_clips: set[int] = set()
    for position, clip_index, _ in ordered:
        if position in seen_positions:
            raise CaptionError(f"Assembly report repeats position {position}.")
        if clip_index in seen_clips:
            raise CaptionError(f"Assembly report repeats clip_index {clip_index}.")
        seen_positions.add(position)
        seen_clips.add(clip_index)

    timings: list[ClipTiming] = []
    offset = 0.0
    for position, clip_index, duration in sorted(ordered):
        timings.append(
            ClipTiming(
                position=position,
                clip_index=clip_index,
                offset=round(offset, 3),
                duration=round(duration, 3),
            )
        )
        offset += duration
    return timings, final_duration


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def map_transcript(
    transcript: dict,
    timings: list[ClipTiming],
    *,
    final_duration: float | None = None,
) -> tuple[list[TimelineCue], list[dict[str, object]]]:
    """Project clip-relative segments onto the final timeline.

    Returns the sorted cues plus every dropped entry with its reason.
    """

    by_clip = {timing.clip_index: timing for timing in timings}
    cues: list[TimelineCue] = []
    dropped: list[dict[str, object]] = []

    for clip in transcript.get("clips", []):
        clip_id = clip.get("clip_id") if isinstance(clip, dict) else None
        if not isinstance(clip, dict):
            dropped.append({"clip_id": None, "reason": "clip entry is not an object"})
            continue
        status = clip.get("status")
        if status != "success":
            dropped.append(
                {
                    "clip_id": clip_id,
                    "reason": f"transcript status {status!r}: {clip.get('error')}",
                }
            )
            continue
        clip_index = clip.get("clip_index")
        if not isinstance(clip_index, int) or clip_index not in by_clip:
            dropped.append(
                {"clip_id": clip_id, "reason": "clip is not in the assembly report"}
            )
            continue
        timing = by_clip[clip_index]
        clip_end = timing.offset + timing.duration

        for segment in clip.get("segments") or []:
            if not isinstance(segment, dict):
                dropped.append({"clip_id": clip_id, "reason": "segment is not an object"})
                continue
            start = _number(segment.get("start"))
            end = _number(segment.get("end"))
            text = str(segment.get("text") or "").strip()
            if start is None or end is None:
                dropped.append({"clip_id": clip_id, "reason": "segment has no numeric times"})
                continue
            if not text:
                dropped.append({"clip_id": clip_id, "reason": "segment text is empty"})
                continue
            absolute_start = timing.offset + start
            absolute_end = timing.offset + end
            if absolute_end <= 0 or absolute_start >= clip_end:
                dropped.append({"clip_id": clip_id, "reason": "segment lies outside its clip"})
                continue
            absolute_start = max(0.0, absolute_start)
            absolute_end = min(absolute_end, clip_end)
            if final_duration is not None:
                absolute_start = min(absolute_start, final_duration)
                absolute_end = min(absolute_end, final_duration)
            if absolute_end - absolute_start < MIN_CUE_SECONDS:
                dropped.append({"clip_id": clip_id, "reason": "segment is too short"})
                continue
            cues.append(
                TimelineCue(
                    index=0,
                    start=round(absolute_start, 3),
                    end=round(absolute_end, 3),
                    text=text,
                    clip_index=clip_index,
                )
            )

    cues.sort(key=lambda cue: (cue.start, cue.end))
    ordered = [
        TimelineCue(
            index=index,
            start=cue.start,
            end=cue.end,
            text=cue.text,
            clip_index=cue.clip_index,
        )
        for index, cue in enumerate(cues, start=1)
    ]
    return ordered, dropped


def validate_cues(cues: list[TimelineCue], final_duration: float | None) -> list[str]:
    """Return warnings about negative, overlapping or out-of-range cues."""

    warnings: list[str] = []
    previous_end = 0.0
    for cue in cues:
        if cue.start < 0 or cue.end < 0:
            warnings.append(f"cue {cue.index} has a negative timestamp")
        if cue.end <= cue.start:
            warnings.append(f"cue {cue.index} ends before it starts")
        if cue.start < previous_end - 0.001:
            warnings.append(f"cue {cue.index} overlaps the previous cue")
        if final_duration is not None and cue.end > final_duration + 0.001:
            warnings.append(f"cue {cue.index} extends past the final duration")
        previous_end = max(previous_end, cue.end)
    return warnings


def wrap_lines(text: str, width: int = MAX_LINE_CHARS) -> list[str]:
    """Greedy word wrap into lines no longer than ``width`` (except long words)."""

    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def wrap_text(text: str, width: int = MAX_LINE_CHARS) -> str:
    """Wrap caption text into reading-friendly lines."""

    return "\n".join(wrap_lines(text, width))


def refine_cues(
    cues: list[TimelineCue],
    *,
    final_duration: float | None = None,
    min_duration: float = MIN_CUE_DURATION,
) -> tuple[list[TimelineCue], list[dict[str, object]]]:
    """Make cues readable without moving them outside their original spans.

    Long cues are split proportionally *inside* their own interval, text is
    wrapped, overlaps are trimmed or dropped, and very short cues are
    extended into following silence only. Every change is recorded.
    """

    adjustments: list[dict[str, object]] = []

    def note(action: str, reason: str, before: dict, after: dict) -> None:
        adjustments.append({"action": action, "reason": reason, "before": before, "after": after})

    expanded: list[TimelineCue] = []
    for cue in cues:
        text = " ".join(cue.text.split())
        lines = wrap_lines(text)
        if len(lines) <= MAX_LINES:
            wrapped = "\n".join(lines)
            if wrapped != cue.text:
                note("wrapped", "wrapped to reading width", {"text": cue.text}, {"text": wrapped})
            expanded.append(replace(cue, text=wrapped))
            continue
        chunks = [
            "\n".join(lines[index : index + MAX_LINES])
            for index in range(0, len(lines), MAX_LINES)
        ]
        total = sum(len(chunk.replace("\n", " ")) for chunk in chunks) or 1
        span = cue.end - cue.start
        cursor = cue.start
        for chunk in chunks:
            share = span * len(chunk.replace("\n", " ")) / total
            start, end = cursor, min(cursor + share, cue.end)
            cursor = end
            expanded.append(
                replace(
                    cue,
                    start=round(start, 3),
                    end=round(end, 3),
                    text=chunk,
                )
            )
        note(
            "split",
            f"long text split into {len(chunks)} cues inside the original span",
            {"start": cue.start, "end": cue.end, "text": cue.text},
            {"count": len(chunks)},
        )

    result: list[TimelineCue] = []
    for position, cue in enumerate(expanded):
        start, end = cue.start, cue.end
        if result and start < result[-1].end:
            new_start = result[-1].end
            if end - new_start < MIN_REFINED_CUE:
                note(
                    "dropped",
                    "overlaps the previous cue",
                    {"start": start, "end": end, "text": cue.text},
                    {},
                )
                continue
            note(
                "trimmed",
                "start moved after the previous cue",
                {"start": start, "end": end},
                {"start": new_start, "end": end},
            )
            start = new_start
        if end - start < min_duration:
            next_start = expanded[position + 1].start if position + 1 < len(expanded) else None
            limit = next_start - 0.05 if next_start is not None else float("inf")
            if final_duration is not None:
                limit = min(limit, final_duration)
            new_end = min(start + min_duration, limit)
            if new_end > end:
                note(
                    "extended",
                    "short cue extended into following silence",
                    {"start": start, "end": end},
                    {"start": start, "end": round(new_end, 3)},
                )
                end = new_end
        result.append(
            replace(cue, start=round(start, 3), end=round(end, 3))
        )

    reindexed = [replace(cue, index=index) for index, cue in enumerate(result, start=1)]
    return reindexed, adjustments


def _clock(seconds: float, separator: str) -> str:
    milliseconds = int(round(max(seconds, 0.0) * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole:02d}{separator}{millis:03d}"


def render_srt(cues: list[TimelineCue]) -> str:
    """SubRip output with comma millisecond separators."""

    blocks = []
    for cue in cues:
        blocks.append(
            f"{cue.index}\n"
            f"{_clock(cue.start, ',')} --> {_clock(cue.end, ',')}\n"
            f"{cue.text}\n"
        )
    return "\n".join(blocks)


def render_vtt(cues: list[TimelineCue]) -> str:
    """WebVTT output with dot millisecond separators."""

    blocks = ["WEBVTT\n"]
    for cue in cues:
        blocks.append(
            f"{_clock(cue.start, '.')} --> {_clock(cue.end, '.')}\n{cue.text}\n"
        )
    return "\n".join(blocks)


def build_caption_report(
    *,
    transcript_path: str | Path,
    assembly_report_path: str | Path,
    cues: list[TimelineCue],
    dropped: list[dict[str, object]],
    warnings: list[str],
    final_duration: float | None,
    srt_path: str | Path | None,
    vtt_path: str | Path | None,
    adjustments: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Structured record of one caption job."""

    changes = adjustments or []
    return {
        "schema_version": 1,
        "milestone": "M5b",
        "transcript": str(transcript_path),
        "assembly_report": str(assembly_report_path),
        "summary": {
            "cues": len(cues),
            "dropped": len(dropped),
            "warnings": len(warnings),
            "adjustments": len(changes),
            "final_duration_seconds": final_duration,
        },
        "outputs": {
            "srt": str(srt_path) if srt_path else None,
            "vtt": str(vtt_path) if vtt_path else None,
        },
        "warnings": warnings,
        "dropped": dropped,
        "adjustments": changes,
        "cues": [cue.to_dict() for cue in cues],
    }
