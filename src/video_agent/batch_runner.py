"""Execute a validated batch job and write the combined edit decision list."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from video_agent.batch import BatchJob
from video_agent.cutter import CutError, cut_segment, unique_path
from video_agent.edit_list import build_clip_edit_list, write_json
from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.manifest import new_job_id


@dataclass(frozen=True)
class BatchOutcome:
    """Summary of one executed batch job."""

    job_id: str
    job_dir: Path
    edl_path: Path
    succeeded: int
    failed: int


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_filename(name: str) -> str:
    forbidden = '<>:"/\\|?*'
    cleaned = "".join(
        "_" if char in forbidden or ord(char) < 32 else char for char in name
    )
    return cleaned.strip(" .") or "clip"


def _source_records(job: BatchJob) -> list[dict[str, object]]:
    seen: dict[int, dict[str, object]] = {}
    for clip in job.clips:
        video = clip.segment.video
        if video.index not in seen:
            seen[video.index] = {
                "video_index": video.index,
                "source_path": video.source_path,
                "filename": video.filename,
                "duration_seconds": video.duration,
                "width": video.width,
                "height": video.height,
            }
    return [seen[index] for index in sorted(seen)]


def build_combined_edl(
    *,
    job: BatchJob,
    job_id: str,
    tools: FFmpegTools,
    clip_entries: list[dict[str, object]],
) -> dict[str, object]:
    """One EDL document describing every requested clip and its outcome."""

    succeeded = sum(1 for entry in clip_entries if entry["status"] == "success")
    return {
        "job_id": job_id,
        "milestone": "M3",
        "created_at": _now(),
        "job_file": str(job.path),
        "source_manifest": str(job.manifest_path),
        "tools": {
            "ffmpeg": {"path": str(tools.ffmpeg), "version": tools.ffmpeg_version},
            "ffprobe": {"path": str(tools.ffprobe), "version": tools.ffprobe_version},
        },
        "sources": _source_records(job),
        "summary": {
            "requested_clips": len(clip_entries),
            "succeeded": succeeded,
            "failed": len(clip_entries) - succeeded,
        },
        "clips": clip_entries,
    }


def run_batch(
    job: BatchJob,
    tools: FFmpegTools,
    output_root: str | Path,
) -> BatchOutcome:
    """Cut every clip of a validated job, continuing past individual failures."""

    job_id = job.job_id or new_job_id()
    root = Path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    job_dir = unique_path(root / job_id)
    job_dir.mkdir(parents=True)
    clips_dir = job_dir / "clips"
    edits_dir = job_dir / "edit_lists"

    entries: list[dict[str, object]] = []
    for clip in job.clips:
        segment = clip.segment
        entry: dict[str, object] = {
            "clip_index": clip.index,
            "clip_name": clip.name,
            "video_index": segment.video.index,
            "source_path": segment.video.source_path,
            "start_seconds": segment.start,
            "end_seconds": segment.end,
            "requested_duration_seconds": segment.duration,
            "mode": clip.mode,
            "resolved_mode": None,
            "codec": clip.codec,
            "status": "failed",
            "output_path": None,
            "output_duration_seconds": None,
            "edit_list_path": None,
            "error": None,
        }
        try:
            result = cut_segment(
                tools,
                segment,
                clips_dir,
                requested_mode=clip.mode,
                codec=clip.codec,
                segment_index=clip.index,
            )
        except CutError as exc:
            entry["error"] = str(exc)
            entries.append(entry)
            continue

        if clip.name:
            target = unique_path(clips_dir / f"{_safe_filename(clip.name)}.mp4")
            try:
                result.output_path.rename(target)
                result = replace(result, output_path=target)
            except OSError as exc:
                entry["name_error"] = f"Could not rename to requested name: {exc}"

        edit_list = build_clip_edit_list(
            segment, result, job_id=job_id, source_manifest=job.manifest_path
        )
        edit_path = write_json(
            edit_list, edits_dir / f"{result.output_path.stem}.edit.json"
        )
        entry.update(
            status="success",
            resolved_mode=result.mode,
            output_path=str(result.output_path),
            output_duration_seconds=result.duration_seconds,
            edit_list_path=str(edit_path),
        )
        entries.append(entry)

    edl = build_combined_edl(job=job, job_id=job_id, tools=tools, clip_entries=entries)
    edl_path = write_json(edl, job_dir / "edl.json")
    succeeded = sum(1 for entry in entries if entry["status"] == "success")
    return BatchOutcome(
        job_id=job_id,
        job_dir=job_dir,
        edl_path=edl_path,
        succeeded=succeeded,
        failed=len(entries) - succeeded,
    )
