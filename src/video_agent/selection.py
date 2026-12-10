"""Timestamp parsing and clip selection against an M1 manifest.

The M1 manifest is only ever read here - never modified.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path


class SelectionError(ValueError):
    """Raised for an unusable manifest entry or an invalid selection."""


@dataclass(frozen=True)
class ManifestVideo:
    """One video entry from an M1 manifest."""

    index: int
    source_path: str
    filename: str
    duration: float
    width: int | None
    height: int | None
    contact_sheet: str | None


@dataclass(frozen=True)
class Segment:
    """One validated [start, end) cut of a source video."""

    video: ManifestVideo
    start: float
    end: float

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)


def parse_timestamp(text: str | float) -> float:
    """Parse 'SS', 'SS.mmm', 'MM:SS' or 'HH:MM:SS[.mmm]' into seconds."""

    value = str(text).strip()
    if not value:
        raise SelectionError("Timestamp is empty.")
    parts = value.split(":")
    if len(parts) > 3:
        raise SelectionError(
            f"Invalid timestamp {text!r}: use seconds, MM:SS or HH:MM:SS[.mmm]."
        )
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        raise SelectionError(f"Invalid timestamp {text!r}: not a number.") from None
    if not all(math.isfinite(number) for number in numbers):
        raise SelectionError(f"Invalid timestamp {text!r}: must be finite.")
    if any(number < 0 for number in numbers):
        raise SelectionError(f"Invalid timestamp {text!r}: cannot be negative.")
    if len(parts) >= 2 and numbers[-1] >= 60:
        raise SelectionError(
            f"Invalid timestamp {text!r}: seconds must be below 60 when using MM:SS."
        )
    if len(parts) == 3 and numbers[-2] >= 60:
        raise SelectionError(
            f"Invalid timestamp {text!r}: minutes must be below 60 in HH:MM:SS."
        )
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return round(seconds, 3)


def format_timestamp(seconds: float) -> str:
    """Render seconds as HH:MM:SS.mmm for previews and filenames."""

    total = max(seconds, 0.0)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{int(hours):02d}:{int(minutes):02d}:{secs:06.3f}"


def load_manifest(path: str | Path) -> list[ManifestVideo]:
    """Load and validate the video list of an M1 manifest."""

    manifest_path = Path(path)
    if not manifest_path.is_file():
        raise SelectionError(f"Manifest not found: {manifest_path}")
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SelectionError(f"Manifest is not readable JSON: {exc}") from exc
    entries = document.get("videos") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise SelectionError("Manifest has no 'videos' list.")

    videos: list[ManifestVideo] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise SelectionError(f"Manifest video #{index} is not an object.")
        source = entry.get("source_path")
        duration = entry.get("duration_seconds")
        if not isinstance(source, str) or not source:
            raise SelectionError(f"Manifest video #{index} has no source_path.")
        if not isinstance(duration, int | float) or duration <= 0:
            raise SelectionError(
                f"Manifest video #{index} has no positive duration_seconds."
            )
        if not Path(source).is_file():
            raise SelectionError(f"Source file for video #{index} no longer exists: {source}")
        videos.append(
            ManifestVideo(
                index=index,
                source_path=source,
                filename=entry.get("filename") or Path(source).name,
                duration=float(duration),
                width=entry.get("width"),
                height=entry.get("height"),
                contact_sheet=entry.get("contact_sheet"),
            )
        )
    if not videos:
        raise SelectionError("Manifest contains no successfully scanned videos.")
    return videos


def resolve_video(videos: list[ManifestVideo], selector: str | int) -> ManifestVideo:
    """Find a video by manifest index, filename or full source path."""

    text = str(selector).strip()
    if text.isdigit():
        index = int(text)
        if not 0 <= index < len(videos):
            raise SelectionError(
                f"Video index {index} is out of range (0-{len(videos) - 1})."
            )
        return videos[index]

    matches = [video for video in videos if video.source_path.lower() == text.lower()]
    if not matches:
        wanted = Path(text).name.lower()
        matches = [video for video in videos if video.filename.lower() == wanted]
    if not matches:
        available = ", ".join(f"[{video.index}] {video.filename}" for video in videos)
        raise SelectionError(
            f"No video matches {selector!r}. Available: {available}"
        )
    if len(matches) > 1:
        raise SelectionError(
            f"{selector!r} matches {len(matches)} videos; use an index or full path."
        )
    return matches[0]


def build_segment(video: ManifestVideo, start_text: str, end_text: str) -> Segment:
    """Validate one timestamp pair against the source duration."""

    start = parse_timestamp(start_text)
    end = parse_timestamp(end_text)
    if start >= video.duration:
        raise SelectionError(
            f"Start {format_timestamp(start)} is beyond the source duration "
            f"{format_timestamp(video.duration)}."
        )
    if end > video.duration + 0.001:
        raise SelectionError(
            f"End {format_timestamp(end)} exceeds the source duration "
            f"{format_timestamp(video.duration)}."
        )
    end = min(end, video.duration)
    if end - start <= 0:
        raise SelectionError(
            f"Segment from {format_timestamp(start)} to {format_timestamp(end)} "
            "is empty or reversed."
        )
    return Segment(video=video, start=round(start, 3), end=round(end, 3))


def format_preview(segments: list[Segment]) -> str:
    """Human-readable list of the requested edit decisions."""

    lines = [f"Edit decisions ({len(segments)}):"]
    for index, segment in enumerate(segments):
        video = segment.video
        lines.append(
            f"  [{index}] video #{video.index} {video.filename}: "
            f"{format_timestamp(segment.start)} -> {format_timestamp(segment.end)} "
            f"({segment.duration:.3f}s)"
        )
        lines.append(f"      source: {video.source_path}")
    return "\n".join(lines)
