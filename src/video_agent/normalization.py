"""Normalize one clip to a uniform intermediate for concatenation.

Every clip is scaled (aspect preserved) and padded onto the same canvas,
converted to the same fps/pixel format/codecs and given stereo 48 kHz audio -
synthetic silence when the source has no audio stream.
"""

from __future__ import annotations

import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.media_scanner import MediaInfo, MediaProbeError, probe_media


class NormalizationError(RuntimeError):
    """Raised when one clip cannot be normalized."""


DEFAULT_FPS_CAP = 30.0
DEFAULT_VIDEO_CODEC = "h264_mf"
DEFAULT_VIDEO_BITRATE = "4M"
DEFAULT_AUDIO_BITRATE = "128k"
AUDIO_RATE = 48000
AUDIO_CHANNELS = 2
_RESOLUTION_RE = re.compile(r"^(\d{2,5})[xX](\d{2,5})$")
_BITRATE_RE = re.compile(r"^\d+[kKmM]?$")


@dataclass(frozen=True)
class TargetProfile:
    """The single output profile every clip is normalized to."""

    width: int
    height: int
    fps: float
    video_codec: str
    video_bitrate: str
    audio_bitrate: str = DEFAULT_AUDIO_BITRATE


@dataclass(frozen=True)
class NormalizedClip:
    """One verified intermediate file."""

    source: Path
    output: Path
    duration_seconds: float | None
    has_audio: bool
    video_codec: str | None


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _even_up(value: int) -> int:
    return int(math.ceil(value / 2) * 2)


def parse_resolution(text: str) -> tuple[int, int]:
    """Parse 'WxH'; explicit values must already be even."""

    match = _RESOLUTION_RE.match(text.strip())
    if not match:
        raise NormalizationError(f"Invalid resolution {text!r}; use WIDTHxHEIGHT.")
    width, height = int(match.group(1)), int(match.group(2))
    if width % 2 or height % 2:
        raise NormalizationError(
            f"Resolution {width}x{height} is odd; H.264 requires even width and height."
        )
    return width, height


def validate_bitrate(text: str) -> str:
    if not _BITRATE_RE.match(text):
        raise NormalizationError(f"Invalid video bitrate {text!r} (examples: 4M, 2500k).")
    return text


def build_target_profile(
    infos: list[MediaInfo],
    *,
    resolution: str | None = None,
    fps: float | None = None,
    video_codec: str = DEFAULT_VIDEO_CODEC,
    video_bitrate: str = DEFAULT_VIDEO_BITRATE,
) -> TargetProfile:
    """One canvas/fps/codec profile from all clip metadata.

    Defaults: largest clip dimensions (rounded up to even), highest fps
    capped at 30.
    """

    if resolution:
        width, height = parse_resolution(resolution)
    else:
        widths = [info.width for info in infos if info.width]
        heights = [info.height for info in infos if info.height]
        if not widths or not heights:
            raise NormalizationError("Cannot determine clip dimensions.")
        width, height = _even_up(max(widths)), _even_up(max(heights))

    if fps is None:
        rates = [info.frame_rate for info in infos if info.frame_rate]
        chosen_fps = min(max(rates), DEFAULT_FPS_CAP) if rates else DEFAULT_FPS_CAP
    else:
        chosen_fps = float(fps)
        if not math.isfinite(chosen_fps) or chosen_fps <= 0 or chosen_fps > 240:
            raise NormalizationError(f"Invalid fps {fps!r}; expected 0 < fps <= 240.")

    return TargetProfile(
        width=width,
        height=height,
        fps=round(chosen_fps, 3),
        video_codec=video_codec,
        video_bitrate=validate_bitrate(video_bitrate),
    )


def verify_encoder(ffmpeg: Path, codec: str) -> bool:
    """Check the encoder is listed and encodes one frame successfully."""

    try:
        listing = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if listing.returncode != 0 or not re.search(rf"\b{re.escape(codec)}\b", listing.stdout):
        return False
    try:
        trial = subprocess.run(
            [
                str(ffmpeg), "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=black:s=64x64:r=1",
                "-frames:v", "1", "-c:v", codec, "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return trial.returncode == 0


def choose_encoder(
    ffmpeg: Path,
    preferred: str = DEFAULT_VIDEO_CODEC,
    fallback: str = "mpeg4",
) -> tuple[str, str | None]:
    """Return (codec, fallback_reason). Never switches silently."""

    if verify_encoder(ffmpeg, preferred):
        return preferred, None
    if verify_encoder(ffmpeg, fallback):
        return fallback, f"{preferred} unavailable or unsupported; using {fallback}"
    raise NormalizationError(
        f"Neither {preferred} nor {fallback} can encode on this machine."
    )


def build_normalize_command(
    ffmpeg: Path,
    source: Path,
    destination: Path,
    target: TargetProfile,
    *,
    has_audio: bool,
) -> list[str]:
    """FFmpeg argument list for one normalization pass."""

    video_filter = (
        f"scale={target.width}:{target.height}:force_original_aspect_ratio=decrease,"
        f"pad={target.width}:{target.height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1,fps={target.fps},format=yuv420p"
    )
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(source),
    ]
    if not has_audio:
        command += ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo"]
    command += [
        "-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
        "-sn", "-dn", "-vf", video_filter,
        "-c:v", target.video_codec, "-b:v", target.video_bitrate,
        "-c:a", "aac", "-b:a", target.audio_bitrate,
        "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
    ]
    if not has_audio:
        command += ["-shortest"]
    command += ["-movflags", "+faststart", str(destination)]
    return command


def normalize_clip(
    tools: FFmpegTools,
    clip_path: str | Path,
    destination: str | Path,
    target: TargetProfile,
) -> NormalizedClip:
    """Normalize and verify one clip; never overwrites or keeps partial files."""

    source = Path(clip_path)
    if not source.is_file():
        raise NormalizationError(f"Clip not found: {source}")
    try:
        info = probe_media(tools.ffprobe, source)
    except MediaProbeError as exc:
        raise NormalizationError(f"{source.name}: {exc}") from exc

    output = Path(destination)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise NormalizationError(f"Refusing to overwrite existing file: {output}")

    has_audio = info.audio_codec is not None
    command = build_normalize_command(
        tools.ffmpeg, source, output, target, has_audio=has_audio
    )
    # The MediaFoundation H.264 encoder on this old GPU can crash
    # intermittently; one retry with identical settings is allowed, never a
    # silent codec or quality change.
    last_reason = "unknown failure"
    for _attempt in range(2):
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=_subprocess_flags(),
            )
        except OSError as exc:
            raise NormalizationError(f"FFmpeg could not be started: {exc}") from exc

        try:
            _, stderr = process.communicate()
        except BaseException:
            process.kill()
            process.wait()
            _remove_partial(output)
            raise

        if (
            process.returncode == 0
            and output.is_file()
            and output.stat().st_size > 0
        ):
            break
        _remove_partial(output)
        lines = [line for line in (stderr or "").strip().splitlines() if line.strip()]
        last_reason = lines[-1] if lines else f"exit code {process.returncode}"
    else:
        raise NormalizationError(
            f"FFmpeg failed normalizing {source.name} after 2 attempts: {last_reason}"
        )

    try:
        verified = probe_media(tools.ffprobe, output)
    except MediaProbeError as exc:
        _remove_partial(output)
        raise NormalizationError(f"Intermediate failed verification: {exc}") from exc
    if (verified.width, verified.height) != (target.width, target.height):
        _remove_partial(output)
        raise NormalizationError(
            f"Intermediate is {verified.width}x{verified.height}, "
            f"expected {target.width}x{target.height}."
        )
    if verified.audio_codec is None:
        _remove_partial(output)
        raise NormalizationError("Intermediate has no audio stream.")

    return NormalizedClip(
        source=source,
        output=output,
        duration_seconds=verified.duration_seconds,
        has_audio=has_audio,
        video_codec=verified.video_codec,
    )


def _remove_partial(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
