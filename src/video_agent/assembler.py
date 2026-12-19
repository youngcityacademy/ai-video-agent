"""Assemble an ordered M3 EDL into one verified review MP4.

Pipeline: probe clips -> uniform profile -> normalize sequentially ->
concat demuxer -> FFprobe verification -> atomic finalize -> report.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from video_agent.assembly import AssemblyPlan, PlannedClip
from video_agent.cutter import unique_path
from video_agent.edit_list import write_json
from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.manifest import new_job_id
from video_agent.media_scanner import MediaInfo, MediaProbeError, probe_media
from video_agent.normalization import (
    NormalizationError,
    NormalizedClip,
    TargetProfile,
    build_target_profile,
    choose_encoder,
    normalize_clip,
)


class AssemblyFailed(RuntimeError):
    """Raised when the sequence cannot be assembled safely."""


@dataclass(frozen=True)
class AssemblyPrep:
    """Everything needed to assemble, computed without writing files."""

    plan: AssemblyPlan
    target: TargetProfile
    clip_infos: tuple[MediaInfo, ...]
    codec: str
    codec_fallback_reason: str | None


@dataclass(frozen=True)
class AssemblyOutcome:
    """Summary of one completed assembly."""

    job_id: str
    job_dir: Path
    final_path: Path
    report_path: Path
    duration_seconds: float | None
    assembled: int
    skipped: int


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def build_prep(
    plan: AssemblyPlan,
    tools: FFmpegTools,
    *,
    resolution: str | None = None,
    fps: float | None = None,
    video_bitrate: str = "4M",
) -> AssemblyPrep:
    """Probe every clip and establish the uniform output profile."""

    infos: list[MediaInfo] = []
    for clip in plan.clips:
        try:
            infos.append(probe_media(tools.ffprobe, clip.path))
        except MediaProbeError as exc:
            raise AssemblyFailed(f"Cannot probe {clip.path.name}: {exc}") from exc

    try:
        codec, fallback_reason = choose_encoder(tools.ffmpeg)
        target = build_target_profile(
            infos,
            resolution=resolution,
            fps=fps,
            video_codec=codec,
            video_bitrate=video_bitrate,
        )
    except NormalizationError as exc:
        raise AssemblyFailed(str(exc)) from exc

    return AssemblyPrep(
        plan=plan,
        target=target,
        clip_infos=tuple(infos),
        codec=codec,
        codec_fallback_reason=fallback_reason,
    )


def format_prep(prep: AssemblyPrep) -> str:
    """Human-readable target profile and per-clip probe summary."""

    target = prep.target
    lines = [
        f"Target profile: {target.width}x{target.height} @ {target.fps} fps, "
        f"{target.video_codec} {target.video_bitrate}, "
        f"aac {target.audio_bitrate} 48000 Hz stereo",
        f"Encoder: {prep.codec}"
        + (f"  ({prep.codec_fallback_reason})" if prep.codec_fallback_reason else ""),
        "Input clips:",
    ]
    for clip, info in zip(prep.plan.clips, prep.clip_infos, strict=True):
        lines.append(
            f"    [{clip.position}] {clip.path.name}: "
            f"{info.width}x{info.height} @ {info.frame_rate} fps "
            f"{info.video_codec}, audio={info.audio_codec or 'none'}"
        )
    return "\n".join(lines)


def _concat_escape(path: Path) -> str:
    return path.as_posix().replace("'", "'\\''")


def _run_concat(tools: FFmpegTools, concat_file: Path, output: Path) -> None:
    command = [
        str(tools.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy", "-movflags", "+faststart", str(output),
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=_subprocess_flags(),
        )
    except OSError as exc:
        raise AssemblyFailed(f"FFmpeg could not be started: {exc}") from exc
    _, stderr = process.communicate()
    if process.returncode != 0:
        lines = [line for line in (stderr or "").strip().splitlines() if line.strip()]
        reason = lines[-1] if lines else f"exit code {process.returncode}"
        raise AssemblyFailed(f"Concat failed: {reason}")


def _remove(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def assemble(
    prep: AssemblyPrep,
    tools: FFmpegTools,
    output_root: str | Path,
) -> AssemblyOutcome:
    """Normalize, concatenate, verify and finalize one review video."""

    plan = prep.plan
    job_id = new_job_id()
    # Absolute paths only: the concat demuxer resolves list entries relative
    # to the concat file, so a relative output root would break it.
    root = Path(output_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    job_dir = unique_path(root / job_id)
    job_dir.mkdir(parents=True)
    temp_dir = job_dir / "tmp"
    temp_dir.mkdir()
    report_path = job_dir / "assembly_report.json"

    report: dict[str, object] = {
        "job_id": job_id,
        "milestone": "M4",
        "created_at": _now(),
        "source_edl": str(plan.edl_path),
        "source_edl_job_id": plan.edl_job_id,
        "tools": {
            "ffmpeg": {"path": str(tools.ffmpeg), "version": tools.ffmpeg_version},
            "ffprobe": {"path": str(tools.ffprobe), "version": tools.ffprobe_version},
        },
        "profile": {
            "width": prep.target.width,
            "height": prep.target.height,
            "fps": prep.target.fps,
            "video_codec_requested": "h264_mf",
            "video_codec_used": prep.codec,
            "codec_fallback_reason": prep.codec_fallback_reason,
            "video_bitrate": prep.target.video_bitrate,
            "audio": "aac 128k 48000 Hz stereo",
        },
        "summary": {
            "requested": len(plan.clips) + len(plan.skipped),
            "assembled": 0,
            "skipped_failed": len(plan.skipped),
            "status": "failed",
        },
        "clips": [],
        "skipped": [
            {
                "clip_index": skipped.clip_index,
                "reason": "M3 status failed",
                "error": skipped.error,
            }
            for skipped in plan.skipped
        ],
        "final_output": None,
        "error": None,
    }
    clip_rows: list[dict[str, object]] = []
    partial = job_dir / "review.partial.mp4"

    try:
        normalized: list[tuple[PlannedClip, NormalizedClip]] = []
        for clip in plan.clips:
            destination = temp_dir / f"normalized_{clip.position:03d}.mp4"
            result = normalize_clip(tools, clip.path, destination, prep.target)
            normalized.append((clip, result))
            clip_rows.append(
                {
                    "position": clip.position,
                    "clip_index": clip.clip_index,
                    "clip_name": clip.name,
                    "source_clip_path": str(clip.path),
                    "normalized_duration_seconds": result.duration_seconds,
                    "has_audio": result.has_audio,
                }
            )
        report["clips"] = clip_rows

        concat_file = temp_dir / "concat.txt"
        concat_file.write_text(
            "".join(f"file '{_concat_escape(result.output)}'\n" for _, result in normalized),
            encoding="utf-8",
        )
        _run_concat(tools, concat_file, partial)

        try:
            verified = probe_media(tools.ffprobe, partial)
        except MediaProbeError as exc:
            raise AssemblyFailed(f"Final output failed verification: {exc}") from exc
        expected = sum(result.duration_seconds or 0.0 for _, result in normalized)
        actual = verified.duration_seconds or 0.0
        if abs(actual - expected) > max(1.5, 0.03 * expected):
            raise AssemblyFailed(
                f"Final duration {actual:.3f}s differs from expected {expected:.3f}s."
            )
        if verified.video_codec is None or verified.audio_codec is None:
            raise AssemblyFailed("Final output is missing a video or audio stream.")
        if (verified.width, verified.height) != (prep.target.width, prep.target.height):
            raise AssemblyFailed(
                f"Final output is {verified.width}x{verified.height}, "
                f"expected {prep.target.width}x{prep.target.height}."
            )

        final_path = unique_path(job_dir / "review.mp4")
        partial.replace(final_path)  # atomic on the same volume

        report["summary"] = {
            "requested": len(plan.clips) + len(plan.skipped),
            "assembled": len(normalized),
            "skipped_failed": len(plan.skipped),
            "status": "success",
        }
        report["final_output"] = {
            "path": str(final_path),
            "duration_seconds": verified.duration_seconds,
            "width": verified.width,
            "height": verified.height,
            "video_codec": verified.video_codec,
            "audio_codec": verified.audio_codec,
            "size_bytes": verified.size_bytes,
        }
        write_json(report, report_path)
        return AssemblyOutcome(
            job_id=job_id,
            job_dir=job_dir,
            final_path=final_path,
            report_path=report_path,
            duration_seconds=verified.duration_seconds,
            assembled=len(normalized),
            skipped=len(plan.skipped),
        )
    except (NormalizationError, AssemblyFailed, OSError) as exc:
        _remove(partial)
        report["error"] = str(exc)
        write_json(report, report_path)
        raise AssemblyFailed(f"{exc} (job: {job_dir})") from exc
    finally:
        _remove_tree(temp_dir)


def _remove_tree(directory: Path) -> None:
    try:
        if directory.is_dir():
            shutil.rmtree(directory)
    except OSError:
        pass
