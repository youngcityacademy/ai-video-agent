"""FFmpeg clip cutting: stream copy when safe, re-encode when accuracy matters.

Sources are only ever read. Every output path is created fresh (numbered
variants instead of overwriting), and partial files are deleted on failure.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.media_scanner import MediaProbeError, probe_media
from video_agent.selection import Segment


class CutError(RuntimeError):
    """Raised when one segment cannot be cut."""


DEFAULT_REENCODE_CODEC = "h264_mf"
DEFAULT_VIDEO_BITRATE = "4M"
DEFAULT_AUDIO_BITRATE = "128k"
KEYFRAME_TOLERANCE = 0.5
SHORT_SEGMENT = 1.0


@dataclass(frozen=True)
class CutResult:
    """Outcome of one successful cut."""

    segment_index: int
    output_path: Path
    mode: str
    video_codec: str | None
    duration_seconds: float | None
    size_bytes: int


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _safe_stem(stem: str) -> str:
    forbidden = '<>:"/\\|?*'
    cleaned = "".join("_" if char in forbidden or ord(char) < 32 else char for char in stem)
    return cleaned.strip(" .") or "clip"


def _stamp(seconds: float) -> str:
    milliseconds = int(round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole, millis = divmod(remainder, 1000)
    return f"{hours:02d}-{minutes:02d}-{whole:02d}_{millis:03d}"


def unique_path(path: Path) -> Path:
    """Return ``path`` or the first free numbered variant - never overwrite."""

    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise CutError(f"Could not find a free filename near {path}")


def start_is_keyframe_aligned(
    ffprobe: Path,
    source: Path,
    start: float,
    tolerance: float = KEYFRAME_TOLERANCE,
) -> bool:
    """True when a keyframe sits within ``tolerance`` before ``start``."""

    read_start = max(0.0, start - 2.0)
    command = [
        str(ffprobe),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-read_intervals",
        f"{read_start:.3f}%+3.000",
        "-show_entries",
        "frame=pts_time,key_frame",
        "-of",
        "json",
        str(source),
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False

    try:
        frames = json.loads(proc.stdout or "{}").get("frames") or []
    except ValueError:
        return False
    keyframes = []
    for frame in frames:
        if frame.get("key_frame") != 1:
            continue
        try:
            keyframes.append(float(frame["pts_time"]))
        except (KeyError, TypeError, ValueError):
            continue
    before = [moment for moment in keyframes if moment <= start]
    return bool(before) and (start - max(before)) <= tolerance


def choose_mode(
    requested: str,
    ffprobe: Path,
    source: Path,
    segment: Segment,
) -> str:
    """Resolve 'auto' into 'copy' or 'reencode' with a safety-first policy."""

    if requested == "copy":
        return "copy"
    if requested == "reencode":
        return "reencode"
    if requested != "auto":
        raise CutError(f"Unknown cut mode: {requested}")
    if segment.duration < SHORT_SEGMENT:
        return "reencode"
    return (
        "copy"
        if start_is_keyframe_aligned(ffprobe, source, segment.start)
        else "reencode"
    )


def _remove_partial(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def cut_segment(
    tools: FFmpegTools,
    segment: Segment,
    output_dir: str | Path,
    *,
    requested_mode: str = "auto",
    codec: str = DEFAULT_REENCODE_CODEC,
    segment_index: int = 0,
) -> CutResult:
    """Cut one validated segment into ``output_dir`` and verify the result."""

    source = Path(segment.video.source_path)
    if not source.is_file():
        raise CutError(f"Source file not found: {source}")

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    label = f"{_safe_stem(source.stem)}__{_stamp(segment.start)}-{_stamp(segment.end)}"
    output = unique_path(directory / f"{label}.mp4")
    mode = choose_mode(requested_mode, tools.ffprobe, source, segment)

    command = [
        str(tools.ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-ss",
        f"{segment.start:.3f}",
        "-i",
        str(source),
        "-t",
        f"{segment.duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-sn",
        "-dn",
        "-avoid_negative_ts",
        "make_zero",
    ]
    if mode == "copy":
        command += ["-c", "copy"]
    else:
        command += [
            "-c:v",
            codec,
            "-b:v",
            DEFAULT_VIDEO_BITRATE,
            "-c:a",
            "aac",
            "-b:a",
            DEFAULT_AUDIO_BITRATE,
            "-movflags",
            "+faststart",
        ]
    command += ["-n", str(output)]

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=_subprocess_flags(),
        )
    except OSError as exc:
        raise CutError(f"FFmpeg could not be started: {exc}") from exc

    try:
        _, stderr = process.communicate()
    except BaseException:
        process.kill()
        process.wait()
        _remove_partial(output)
        raise

    if process.returncode != 0:
        _remove_partial(output)
        lines = [line for line in (stderr or "").strip().splitlines() if line.strip()]
        reason = lines[-1] if lines else f"exit code {process.returncode}"
        raise CutError(f"FFmpeg failed: {reason}")

    if not output.is_file() or output.stat().st_size == 0:
        _remove_partial(output)
        raise CutError("FFmpeg reported success but wrote no output.")

    try:
        info = probe_media(tools.ffprobe, output)
    except MediaProbeError as exc:
        _remove_partial(output)
        raise CutError(f"Output failed verification: {exc}") from exc

    return CutResult(
        segment_index=segment_index,
        output_path=output,
        mode=mode,
        video_codec=info.video_codec,
        duration_seconds=info.duration_seconds,
        size_bytes=info.size_bytes,
    )
