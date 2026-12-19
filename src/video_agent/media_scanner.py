"""Discover supported video files and read their metadata with FFprobe."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".webm",
    ".m4v",
)

#: FFprobe may be slow on a heavily loaded machine; the timeout is tunable.
FFPROBE_TIMEOUT_ENV = "VIDEO_AGENT_FFPROBE_TIMEOUT"
DEFAULT_FFPROBE_TIMEOUT = 120.0


def probe_timeout() -> float:
    """Seconds FFprobe may take (env override, clamped to at least 10 s)."""

    raw = os.environ.get(FFPROBE_TIMEOUT_ENV)
    try:
        value = float(raw) if raw else DEFAULT_FFPROBE_TIMEOUT
    except ValueError:
        value = DEFAULT_FFPROBE_TIMEOUT
    return max(10.0, value)


class MediaProbeError(RuntimeError):
    """Raised when FFprobe cannot read one media file."""


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _to_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_frame_rate(value: object) -> float | None:
    """Parse FFprobe rational frame rates such as '30000/1001'."""

    if not isinstance(value, str) or not value:
        return None
    numerator, _, denominator = value.partition("/")
    try:
        num = float(numerator)
        den = float(denominator) if denominator else 1.0
    except ValueError:
        return None
    if den == 0:
        return None
    return round(num / den, 3)


@dataclass(frozen=True)
class MediaInfo:
    """Metadata for one video file."""

    source_path: str
    filename: str
    extension: str
    size_bytes: int
    duration_seconds: float | None
    width: int | None
    height: int | None
    video_codec: str | None
    frame_rate: float | None
    pixel_format: str | None
    video_bitrate: int | None
    audio_codec: str | None
    audio_sample_rate: int | None
    audio_channels: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "source_path": self.source_path,
            "filename": self.filename,
            "extension": self.extension,
            "size_bytes": self.size_bytes,
            "duration_seconds": self.duration_seconds,
            "width": self.width,
            "height": self.height,
            "video_codec": self.video_codec,
            "frame_rate": self.frame_rate,
            "pixel_format": self.pixel_format,
            "video_bitrate": self.video_bitrate,
            "audio_codec": self.audio_codec,
            "audio_sample_rate": self.audio_sample_rate,
            "audio_channels": self.audio_channels,
        }


def discover_media(directory: str | os.PathLike[str], *, recursive: bool = False) -> list[Path]:
    """Return supported media files, sorted, with case-insensitive extensions."""

    root = Path(directory).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Input directory does not exist: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Input path is not a directory: {root}")

    entries = root.rglob("*") if recursive else root.glob("*")
    files = [
        entry
        for entry in entries
        if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    return sorted(files, key=lambda path: str(path).lower())


def probe_media(ffprobe: Path, media_path: str | os.PathLike[str]) -> MediaInfo:
    """Read video/audio/file metadata from one media file."""

    path = Path(media_path)
    if not path.is_file():
        raise MediaProbeError(f"File not found: {path}")
    if not os.access(path, os.R_OK):
        raise MediaProbeError(f"File is not readable: {path}")

    # Note: the CapCut FFprobe build rejects -nostdin, so it is not used.
    command = [
        str(ffprobe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=probe_timeout(),
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaProbeError(f"FFprobe could not run: {exc}") from exc

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip().splitlines()
        reason = stderr[-1] if stderr else f"FFprobe exited with {proc.returncode}"
        raise MediaProbeError(f"{path.name}: {reason}")

    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise MediaProbeError(f"{path.name}: FFprobe returned invalid JSON") from exc

    streams = payload.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if video is None:
        raise MediaProbeError(f"{path.name}: no video stream found")

    container = payload.get("format") or {}
    duration = _to_float(container.get("duration")) or _to_float(video.get("duration"))
    bitrate = _to_int(container.get("bit_rate")) or _to_int(video.get("bit_rate"))
    try:
        size_bytes = path.stat().st_size
    except OSError as exc:
        raise MediaProbeError(f"{path.name}: cannot read file size ({exc})") from exc

    return MediaInfo(
        source_path=str(path.resolve()),
        filename=path.name,
        extension=path.suffix.lower(),
        size_bytes=size_bytes,
        duration_seconds=round(duration, 3) if duration is not None else None,
        width=_to_int(video.get("width")),
        height=_to_int(video.get("height")),
        video_codec=video.get("codec_name"),
        frame_rate=parse_frame_rate(video.get("r_frame_rate") or video.get("avg_frame_rate")),
        pixel_format=video.get("pix_fmt"),
        video_bitrate=bitrate,
        audio_codec=audio.get("codec_name") if audio else None,
        audio_sample_rate=_to_int(audio.get("sample_rate")) if audio else None,
        audio_channels=_to_int(audio.get("channels")) if audio else None,
    )
