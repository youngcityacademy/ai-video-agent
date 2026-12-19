"""Versioned M9 visual-analysis report: build, validate, serialize, review."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TypeGuard

from video_agent.cutter import unique_path

SCHEMA = "video_agent.visual_analysis"
SCHEMA_VERSION = 1
MILESTONE = "M9"
TIMESTAMP_TOLERANCE = 0.5


class VisualReportError(ValueError):
    """Raised when a visual report is malformed or cannot be used."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _is_timestamp(value: object) -> TypeGuard[float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def validate_report(
    document: dict, *, check_files: bool = False
) -> list[dict[str, object]]:
    """Every structural check for a visual-analysis report."""

    checks: list[dict[str, object]] = []

    def check(name: str, condition: bool, detail: str) -> None:
        checks.append(
            {"name": name, "status": "pass" if condition else "fail", "detail": detail}
        )

    check("schema", document.get("schema") == SCHEMA, str(document.get("schema")))
    check(
        "schema version",
        document.get("schema_version") == SCHEMA_VERSION,
        str(document.get("schema_version")),
    )
    media = document.get("media") or {}
    duration = media.get("duration_seconds")
    check(
        "positive media duration",
        _is_timestamp(duration) and float(duration) > 0,
        str(duration),
    )
    source = document.get("source") or {}
    check("source reference", bool(source.get("path")), str(source.get("path")))

    limit = float(duration) + TIMESTAMP_TOLERANCE if _is_timestamp(duration) else None

    def within(value: object) -> bool:
        if not _is_timestamp(value) or value < 0:
            return False
        return limit is None or float(value) <= limit

    offenders: list[str] = []
    for frame in document.get("frames") or []:
        if not within(frame.get("timestamp")):
            offenders.append(f"frame {frame.get('index')}")
    for scene in document.get("scenes") or []:
        if not (within(scene.get("start")) and within(scene.get("end"))):
            offenders.append(f"scene {scene.get('scene_index')}")
    for boundary in document.get("scene_boundaries") or []:
        if not within(boundary.get("timestamp")):
            offenders.append("boundary")
    for item in (document.get("black_frames") or []) + (
        document.get("freeze_candidates") or []
    ):
        if not (within(item.get("start")) and within(item.get("end"))):
            offenders.append("interval")
    for representative in document.get("representative_frames") or []:
        if not within(representative.get("timestamp")):
            offenders.append(f"representative {representative.get('frame_index')}")
    for item in document.get("continuity") or []:
        if not (within(item.get("start")) and within(item.get("end"))):
            offenders.append("continuity")
    check("timestamps within the video", not offenders, "; ".join(offenders) or "all bounded")

    scenes = document.get("scenes") or []
    ordered = all(
        scenes[i]["end"] <= scenes[i + 1]["start"] + 0.001
        for i in range(len(scenes) - 1)
    ) if len(scenes) > 1 else True
    check("scenes are ordered and non-overlapping", ordered, f"{len(scenes)} scene(s)")

    scene_indexes = {scene.get("scene_index") for scene in scenes}
    bad_refs = [
        representative.get("scene_index")
        for representative in document.get("representative_frames") or []
        if representative.get("scene_index") not in scene_indexes
    ]
    check(
        "representative frames reference scenes",
        not bad_refs,
        "; ".join(str(item) for item in bad_refs) or "all resolve",
    )

    frame_paths = [
        representative.get("path")
        for representative in document.get("representative_frames") or []
    ]
    check(
        "representative frame paths recorded",
        all(isinstance(path, str) and path for path in frame_paths),
        f"{len(frame_paths)} path(s)",
    )
    if check_files:
        missing = [path for path in frame_paths if not Path(path).is_file()]
        check("representative frame files exist", not missing, "; ".join(missing) or "all exist")

    return checks


def build_report(
    job_id: str,
    analysis: dict[str, object],
    *,
    created_at: str | None = None,
) -> dict[str, object]:
    """Wrap raw analysis sections into the versioned report document."""

    document: dict[str, object] = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "milestone": MILESTONE,
        "job_id": job_id,
        "created_at": created_at or _now(),
        "source": analysis["source"],
        "media": analysis["media"],
        "sampling": analysis["sampling"],
        "frames": analysis["frames"],
        "scene_boundaries": analysis["scene_boundaries"],
        "scenes": analysis["scenes"],
        "black_frames": analysis["black_frames"],
        "freeze_candidates": analysis["freeze_candidates"],
        "representative_frames": analysis["representative_frames"],
        "continuity": analysis["continuity"],
        "warnings": analysis["warnings"],
        "processing": analysis["processing"],
    }
    checks = validate_report(document)
    document["validation"] = {
        "status": "passed" if all(c["status"] == "pass" for c in checks) else "failed",
        "checks": checks,
    }
    return document


def write_report(document: dict, path: str | Path) -> Path:
    """Write the report as UTF-8 JSON; never overwrites an existing one."""

    destination = unique_path(Path(path))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return destination


def load_report(path: str | Path) -> dict:
    """Load and structurally validate a visual report."""

    source = Path(path)
    if not source.is_file():
        raise VisualReportError(f"Visual report not found: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VisualReportError(f"Visual report is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise VisualReportError("Visual report must contain a JSON object.")
    if document.get("schema") != SCHEMA:
        raise VisualReportError(
            f"Not a {SCHEMA} document: {document.get('schema')!r}"
        )
    if document.get("schema_version") != SCHEMA_VERSION:
        raise VisualReportError(
            f"Unsupported visual report version {document.get('schema_version')!r}."
        )
    for key in ("media", "frames", "scenes"):
        if key not in document:
            raise VisualReportError(f"Visual report has no '{key}' section.")
    failures = [
        check for check in validate_report(document) if check["status"] == "fail"
    ]
    if failures:
        raise VisualReportError(
            "Visual report failed validation: "
            + "; ".join(f"{check['name']} ({check['detail']})" for check in failures)
        )
    return document


def format_review(document: dict) -> str:
    """Human-readable report review for the CLI."""

    media = document.get("media") or {}
    lines = [
        f"Visual report {document.get('job_id')} ({document.get('created_at')})",
        f"  source: {document.get('source', {}).get('path')}",
        f"  media: {media.get('width')}x{media.get('height')} "
        f"{media.get('video_codec')} {media.get('duration_seconds')}s "
        f"fps={media.get('frame_rate')} audio={media.get('audio_codec') or 'none'}",
        f"  sampling: every {document.get('sampling', {}).get('interval_seconds')}s, "
        f"{document.get('sampling', {}).get('sampled')} frame(s)",
        f"  scenes ({len(document.get('scenes') or [])}):",
    ]
    for scene in document.get("scenes") or []:
        lines.append(
            f"    #{scene['scene_index']}: {scene['start']:.3f}s - {scene['end']:.3f}s "
            f"({scene['duration']:.3f}s)"
        )
    lines.append(f"  black-frame findings ({len(document.get('black_frames') or [])}):")
    for item in document.get("black_frames") or []:
        lines.append(
            f"    {item['start']:.3f}s - {item['end']:.3f}s {item['classification']} "
            f"({item['duration']:.3f}s, confidence {item['confidence']})"
        )
    lines.append(f"  freeze candidates ({len(document.get('freeze_candidates') or [])}):")
    for item in document.get("freeze_candidates") or []:
        lines.append(
            f"    {item['start']:.3f}s - {item['end']:.3f}s {item['classification']} "
            f"({item['duration']:.3f}s)"
        )
    lines.append(f"  representative frames ({len(document.get('representative_frames') or [])}):")
    for item in document.get("representative_frames") or []:
        lines.append(
            f"    scene {item['scene_index']} @ {item['timestamp']:.3f}s -> {item['path']}"
            f" ({item['reason']})"
        )
    lines.append(f"  continuity findings ({len(document.get('continuity') or [])}):")
    for item in document.get("continuity") or []:
        lines.append(
            f"    {item['category']} between scenes {item['scene_pair']}: "
            f"{item['explanation']}"
        )
    warnings = document.get("warnings") or []
    if warnings:
        lines.append("  warnings:")
        for warning in warnings:
            lines.append(f"    - {warning}")
    processing = document.get("processing") or {}
    if processing:
        lines.append(
            "  processing: "
            + ", ".join(f"{key}={value}s" for key, value in processing.items())
        )
    validation = document.get("validation") or {}
    lines.append(f"  validation: {validation.get('status')}")
    return "\n".join(lines)
