"""Per-clip edit lists and the M2 job manifest."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from video_agent.cutter import CutResult
from video_agent.selection import Segment


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def build_clip_edit_list(
    segment: Segment,
    result: CutResult,
    *,
    job_id: str,
    source_manifest: str | Path,
) -> dict[str, object]:
    """Describe how one output clip was derived from its source."""

    return {
        "job_id": job_id,
        "source_manifest": str(source_manifest),
        "video_index": segment.video.index,
        "source_path": segment.video.source_path,
        "source_duration_seconds": segment.video.duration,
        "start_seconds": segment.start,
        "end_seconds": segment.end,
        "duration_seconds": segment.duration,
        "output_path": str(result.output_path),
        "mode": result.mode,
        "video_codec": result.video_codec,
        "output_duration_seconds": result.duration_seconds,
        "size_bytes": result.size_bytes,
        "created_at": _now(),
    }


def build_m2_manifest(
    *,
    job_id: str,
    source_manifest: str | Path,
    ffmpeg_info: dict[str, str],
    ffprobe_info: dict[str, str],
    selections: list[dict[str, object]],
    clips: list[dict[str, object]],
    failures: list[dict[str, object]],
) -> dict[str, object]:
    """Assemble the M2 manifest; failed selections are always preserved."""

    return {
        "job_id": job_id,
        "milestone": "M2",
        "timestamp": _now(),
        "source_manifest": str(source_manifest),
        "tools": {"ffmpeg": ffmpeg_info, "ffprobe": ffprobe_info},
        "summary": {
            "requested_segments": len(selections),
            "clips_created": len(clips),
            "failed_segments": len(failures),
        },
        "selections": selections,
        "clips": clips,
        "failures": failures,
    }


def write_json(document: dict[str, object], path: str | Path) -> Path:
    """Write UTF-8 JSON (not ASCII-escaped) and return the path."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return destination
