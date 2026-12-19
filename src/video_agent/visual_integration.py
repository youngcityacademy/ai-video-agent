"""Cross-modal analysis: M9 visual structure combined with an M8 transcript.

This module only *reads* the transcript and the visual report and writes a
separate combined report. M8 edit plans and their approval states are never
touched.

Temporal overlap is not semantic understanding: nothing here claims that the
picture matches the spoken words. Findings are marked with honest confidence.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from video_agent.captions import CaptionError, load_assembly_timings
from video_agent.edit_analysis import TranscriptDocument
from video_agent.manifest import new_job_id

SCHEMA = "video_agent.combined_analysis"
SCHEMA_VERSION = 1
BOUNDARY_TOLERANCE = 0.5
LONG_SPEECH = 3.0
LOW_VARIATION = 1.0


class VisualIntegrationError(ValueError):
    """Raised when the combined analysis cannot be built."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _finding(
    category: str,
    *,
    start: float,
    end: float,
    explanation: str,
    evidence: list[str],
    segment_ids: list[str] | None = None,
    scene_indices: list[int] | None = None,
    confidence: str = "medium",
) -> dict[str, Any]:
    return {
        "category": category,
        "segment_ids": segment_ids or [],
        "scene_indices": scene_indices or [],
        "start": round(start, 3),
        "end": round(end, 3),
        "evidence": evidence,
        "explanation": explanation,
        "confidence": confidence,
    }


def align_segments(
    transcript: TranscriptDocument,
    *,
    assembly_report: str | Path | None = None,
    video_duration: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Place clip-relative transcript segments on the final video timeline."""

    warnings: list[str] = []
    offsets: dict[int, float] = {}
    if assembly_report is not None:
        try:
            timings, _final = load_assembly_timings(assembly_report)
        except CaptionError as exc:
            raise VisualIntegrationError(str(exc)) from exc
        offsets = {timing.clip_index: timing.offset for timing in timings}
        method = "assembly_report"
    else:
        offset = 0.0
        for clip in transcript.clips:
            offsets[clip.clip_index] = round(offset, 3)
            offset += clip.duration or 0.0
        method = "sequential_estimate"
        warnings.append(
            "No assembly report supplied: offsets are estimated from clip durations "
            "in EDL order, so alignment may be off by the keyframe overshoot."
        )

    segments: list[dict[str, Any]] = []
    for clip in transcript.clips:
        clip_offset = offsets.get(clip.clip_index)
        if clip_offset is None:
            warnings.append(
                f"Clip {clip.clip_index} is not in the assembly report; "
                "its segments were not aligned."
            )
            continue
        for segment in clip.segments:
            start = round(clip_offset + segment.start, 3)
            end = round(clip_offset + segment.end, 3)
            if video_duration is not None:
                end = min(end, round(video_duration, 3))
            if end <= start:
                warnings.append(f"Segment {segment.segment_id} was outside the video.")
                continue
            segments.append(
                {
                    "segment_id": segment.segment_id,
                    "clip_index": clip.clip_index,
                    "start": start,
                    "end": end,
                    "text": segment.text,
                    "flags": list(segment.flags),
                }
            )
    segments.sort(key=lambda item: (item["start"], item["end"]))
    return segments, {"method": method, "warnings": warnings}


def _scene_variation(
    visual: dict, scene: dict
) -> float | None:
    frames = [
        frame
        for frame in visual.get("frames") or []
        if scene["start"] <= frame["timestamp"] < scene["end"]
        and frame.get("difference_from_previous") is not None
    ]
    if len(frames) < 2:
        return None
    return round(
        sum(frame["difference_from_previous"] for frame in frames) / len(frames), 3
    )


def build_combined_report(
    visual: dict,
    transcript: TranscriptDocument,
    *,
    visual_report_path: str | Path | None = None,
    assembly_report: str | Path | None = None,
    job_id: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Combine visual structure and transcript evidence into one report."""

    duration = float(visual["media"]["duration_seconds"])
    segments, alignment = align_segments(
        transcript, assembly_report=assembly_report, video_duration=duration
    )
    scenes = visual.get("scenes") or []

    associations = []
    for scene in scenes:
        overlapping = [
            segment
            for segment in segments
            if segment["start"] < scene["end"] and segment["end"] > scene["start"]
        ]
        if overlapping:
            associations.append(
                {
                    "scene_index": scene["scene_index"],
                    "segment_ids": [segment["segment_id"] for segment in overlapping],
                    "start": round(max(scene["start"], min(s["start"] for s in overlapping)), 3),
                    "end": round(min(scene["end"], max(s["end"] for s in overlapping)), 3),
                    "overlap_seconds": round(
                        sum(
                            max(0.0, min(scene["end"], s["end"]) - max(scene["start"], s["start"]))
                            for s in overlapping
                        ),
                        3,
                    ),
                }
            )

    findings: list[dict[str, Any]] = []
    boundaries = [scene for scene in scenes[1:]]

    for segment in segments:
        for scene in boundaries:
            if segment["start"] < scene["start"] < segment["end"]:
                findings.append(
                    _finding(
                        "speech_across_scene_change",
                        start=segment["start"],
                        end=segment["end"],
                        segment_ids=[segment["segment_id"]],
                        scene_indices=[scene["scene_index"]],
                        evidence=[
                            f"segment {segment['segment_id']} spans "
                            f"{segment['start']}-{segment['end']}s",
                            f"scene boundary at {scene['start']}s",
                        ],
                        explanation=(
                            "Speech continues across a visual cut; captions and "
                            "visuals may drift apart."
                        ),
                        confidence="medium",
                    )
                )

    for scene in boundaries:
        near = [
            segment
            for segment in segments
            if min(
                abs(scene["start"] - segment["start"]),
                abs(scene["start"] - segment["end"]),
            )
            <= BOUNDARY_TOLERANCE
        ]
        if near:
            findings.append(
                _finding(
                    "scene_change_near_sentence_boundary",
                    start=scene["start"],
                    end=scene["start"],
                    segment_ids=[segment["segment_id"] for segment in near],
                    scene_indices=[scene["scene_index"]],
                    evidence=[
                        f"boundary at {scene['start']}s",
                        *[
                            f"{segment['segment_id']} ends/starts at "
                            f"{segment['end']}/{segment['start']}s"
                            for segment in near
                        ],
                    ],
                    explanation=(
                        "A visual cut happens close to a transcript boundary - "
                        "a good split candidate."
                    ),
                    confidence="medium",
                )
            )

    for item in (visual.get("black_frames") or []) + (visual.get("freeze_candidates") or []):
        overlapping = [
            segment
            for segment in segments
            if segment["start"] < item["end"] and segment["end"] > item["start"]
        ]
        if overlapping:
            findings.append(
                _finding(
                    "visual_interruption_during_speech",
                    start=item["start"],
                    end=item["end"],
                    segment_ids=[segment["segment_id"] for segment in overlapping],
                    evidence=[
                        f"{item['classification']} from {item['start']}s to {item['end']}s",
                        f"speech overlaps: {', '.join(s['segment_id'] for s in overlapping)}",
                    ],
                    explanation="A black or static stretch happens while someone is speaking.",
                    confidence="medium",
                )
            )

    for scene in scenes:
        variation = _scene_variation(visual, scene)
        if variation is None or variation >= LOW_VARIATION:
            continue
        for segment in segments:
            if (
                segment["end"] - segment["start"] >= LONG_SPEECH
                and segment["start"] >= scene["start"]
                and segment["end"] <= scene["end"]
            ):
                findings.append(
                    _finding(
                        "low_visual_variation_during_speech",
                        start=segment["start"],
                        end=segment["end"],
                        segment_ids=[segment["segment_id"]],
                        scene_indices=[scene["scene_index"]],
                        evidence=[
                            f"scene mean frame difference {variation}",
                            f"speech {segment['start']}-{segment['end']}s inside "
                            f"scene {scene['scene_index']}",
                        ],
                        explanation=(
                            "Long speech inside a visually static scene - "
                            "possibly a talking-head or a frozen shot."
                        ),
                        confidence="low",
                    )
                )

    unique: dict[tuple, dict] = {}
    for finding in findings:
        key = (
            finding["category"],
            tuple(finding["segment_ids"]),
            tuple(finding["scene_indices"]),
            finding["start"],
            finding["end"],
        )
        unique.setdefault(key, finding)
    findings = sorted(
        unique.values(),
        key=lambda item: (item["start"], item["category"], str(item["segment_ids"])),
    )
    categories: dict[str, int] = {}
    for finding in findings:
        categories[finding["category"]] = categories.get(finding["category"], 0) + 1

    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "milestone": "M9",
        "job_id": job_id or new_job_id(),
        "created_at": created_at or _now(),
        "visual_report": {
            "path": str(visual_report_path) if visual_report_path else None,
            "job_id": visual.get("job_id"),
        },
        "transcript": {"path": transcript.path, "job_id": transcript.job_id},
        "assembly_report": str(assembly_report) if assembly_report else None,
        "alignment": alignment,
        "segments": segments,
        "associations": associations,
        "findings": findings,
        "summary": {
            "segments": len(segments),
            "scenes": len(scenes),
            "findings": dict(sorted(categories.items())),
        },
    }


def write_combined_report(
    document: dict, path: str | Path
) -> Path:
    """Write the combined report as UTF-8 JSON (never overwriting)."""

    from video_agent.cutter import unique_path

    destination = unique_path(Path(path))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return destination


def load_combined_report(path: str | Path) -> dict:
    """Read a combined report, validating its schema."""

    source = Path(path)
    if not source.is_file():
        raise VisualIntegrationError(f"Combined report not found: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VisualIntegrationError(f"Combined report is not valid JSON: {exc}") from exc
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise VisualIntegrationError("Not a combined-analysis report.")
    if document.get("schema_version") != SCHEMA_VERSION:
        raise VisualIntegrationError(
            f"Unsupported combined report version {document.get('schema_version')!r}."
        )
    return document
