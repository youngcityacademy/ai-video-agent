"""Validated JSON batch job descriptors for multi-clip cutting.

A batch job references one M1 manifest and lists clips to cut from it.
The whole job is validated before any output file is created.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from video_agent.selection import (
    Segment,
    SelectionError,
    build_segment,
    load_manifest,
    resolve_video,
)

VALID_MODES: tuple[str, ...] = ("auto", "copy", "reencode")
DEFAULT_MODE = "auto"
DEFAULT_CODEC = "h264_mf"

_JOB_KEYS = {"job_id", "manifest", "mode", "codec", "output_dir", "clips"}
_CLIP_KEYS = {"video", "start", "end", "name", "mode", "codec"}
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CODEC_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class BatchJobError(ValueError):
    """Raised when a batch descriptor is malformed or inconsistent."""


@dataclass(frozen=True)
class BatchClip:
    """One validated clip request inside a batch job."""

    index: int
    segment: Segment
    name: str | None
    mode: str
    codec: str


@dataclass(frozen=True)
class BatchJob:
    """A fully validated batch descriptor."""

    path: Path
    manifest_path: Path
    job_id: str | None
    output_dir: Path | None
    clips: tuple[BatchClip, ...]


def _reject_unknown(keys: set[str], allowed: set[str], where: str) -> None:
    unknown = sorted(keys - allowed)
    if unknown:
        raise BatchJobError(f"{where}: unknown field(s): {', '.join(unknown)}")


def _require(document: dict, field_name: str, where: str) -> object:
    if field_name not in document:
        raise BatchJobError(f"{where}: missing required field '{field_name}'.")
    return document[field_name]


def _validate_mode(value: object, where: str) -> str:
    if value is None:
        return DEFAULT_MODE
    if not isinstance(value, str) or value not in VALID_MODES:
        raise BatchJobError(
            f"{where}: mode must be one of {', '.join(VALID_MODES)} (got {value!r})."
        )
    return value


def _validate_codec(value: object, where: str) -> str:
    if value is None:
        return DEFAULT_CODEC
    if not isinstance(value, str) or not _CODEC_RE.match(value):
        raise BatchJobError(f"{where}: invalid codec name {value!r}.")
    return value


def _resolve_path(value: object, base: Path, where: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise BatchJobError(f"{where}: expected a non-empty path string.")
    path = Path(value.strip()).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _parse_clip(
    entry: object,
    index: int,
    videos,
    *,
    job_mode: str,
    job_codec: str,
) -> BatchClip:
    where = f"clips[{index}]"
    if not isinstance(entry, dict):
        raise BatchJobError(f"{where}: must be an object.")
    _reject_unknown(set(entry), _CLIP_KEYS, where)

    selector = _require(entry, "video", where)
    start = _require(entry, "start", where)
    end = _require(entry, "end", where)

    try:
        selector_value: str | int = selector if isinstance(selector, int) else str(selector)
        video = resolve_video(videos, selector_value)
        segment = build_segment(video, str(start), str(end))
    except SelectionError as exc:
        raise BatchJobError(f"{where}: {exc}") from None

    name = entry.get("name")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise BatchJobError(f"{where}: name must be a non-empty string.")
        name = name.strip()

    return BatchClip(
        index=index,
        segment=segment,
        name=name,
        mode=_validate_mode(entry.get("mode"), where) if "mode" in entry else job_mode,
        codec=_validate_codec(entry.get("codec"), where) if "codec" in entry else job_codec,
    )


def load_batch_job(path: str | Path) -> BatchJob:
    """Read and fully validate a batch descriptor; creates nothing."""

    job_path = Path(path).expanduser().resolve()
    if not job_path.is_file():
        raise BatchJobError(f"Job file not found: {job_path}")
    try:
        # utf-8-sig tolerates the BOM PowerShell 5.1 writes with -Encoding UTF8.
        document = json.loads(job_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BatchJobError(f"Job file is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise BatchJobError("Job file must contain a JSON object.")

    _reject_unknown(set(document), _JOB_KEYS, "job")
    manifest_value = _require(document, "manifest", "job")
    clips_value = _require(document, "clips", "job")
    if not isinstance(clips_value, list) or not clips_value:
        raise BatchJobError("job: 'clips' must be a non-empty list.")

    job_id = document.get("job_id")
    if job_id is not None and (
        not isinstance(job_id, str) or not _JOB_ID_RE.match(job_id)
    ):
        raise BatchJobError(
            "job: job_id must be 1-64 characters of letters, digits, '.', '_' or '-'."
        )

    output_dir = document.get("output_dir")
    resolved_output = (
        _resolve_path(output_dir, job_path.parent, "job") if output_dir is not None else None
    )
    manifest_path = _resolve_path(manifest_value, job_path.parent, "job")

    try:
        videos = load_manifest(manifest_path)
    except SelectionError as exc:
        raise BatchJobError(f"job: manifest problem: {exc}") from None

    job_mode = _validate_mode(document.get("mode"), "job")
    job_codec = _validate_codec(document.get("codec"), "job")
    clips = tuple(
        _parse_clip(entry, index, videos, job_mode=job_mode, job_codec=job_codec)
        for index, entry in enumerate(clips_value)
    )

    seen_names: dict[str, int] = {}
    for clip in clips:
        if clip.name is None:
            continue
        folded = clip.name.casefold()
        if folded in seen_names:
            raise BatchJobError(
                f"clips[{clip.index}]: duplicate clip name {clip.name!r} "
                f"(already used by clips[{seen_names[folded]}])."
            )
        seen_names[folded] = clip.index

    return BatchJob(
        path=job_path,
        manifest_path=manifest_path,
        job_id=job_id,
        output_dir=resolved_output,
        clips=clips,
    )


def format_batch_plan(job: BatchJob) -> str:
    """Human-readable plan for a validated job (used by dry-run)."""

    lines = [
        f"Batch job: {job.job_id or '(auto-generated id)'}",
        f"  job file:  {job.path}",
        f"  manifest:  {job.manifest_path}",
        f"  output:    {job.output_dir or '(default output/m3)'}",
        f"  clips ({len(job.clips)}):",
    ]
    for clip in job.clips:
        segment = clip.segment
        label = clip.name or f"{Path(segment.video.source_path).stem}@{segment.start:.1f}s"
        lines.append(
            f"    [{clip.index}] {label}: video #{segment.video.index} "
            f"{segment.video.filename} "
            f"{segment.start:.3f}s -> {segment.end:.3f}s "
            f"({segment.duration:.3f}s) mode={clip.mode} codec={clip.codec}"
        )
    return "\n".join(lines)
