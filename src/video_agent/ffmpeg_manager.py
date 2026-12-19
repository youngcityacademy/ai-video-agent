"""Locate and verify the FFmpeg/FFprobe pair bundled with CapCut.

The CapCut version is discovered at runtime and never assumed: the newest
installation that contains a working ffmpeg.exe/ffprobe.exe pair wins.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


class FFmpegNotFoundError(RuntimeError):
    """Raised when no usable FFmpeg/FFprobe pair can be located."""


@dataclass(frozen=True)
class FFmpegTools:
    """Verified executables and the version lines they reported."""

    ffmpeg: Path
    ffprobe: Path
    ffmpeg_version: str
    ffprobe_version: str


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _first_line(output: str) -> str:
    for line in output.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _run_version(executable: Path) -> str:
    try:
        proc = subprocess.run(
            [str(executable), "-version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FFmpegNotFoundError(f"{executable.name} could not be executed: {exc}") from exc
    line = _first_line(proc.stdout or proc.stderr)
    if proc.returncode != 0 or not line:
        raise FFmpegNotFoundError(
            f"{executable.name} did not report a version (exit {proc.returncode})."
        )
    return line


def version_key(name: str) -> tuple[int, ...]:
    """Turn a CapCut folder name like '9.7.1.4203' into a sortable tuple."""

    numbers = tuple(int(part) for part in re.findall(r"\d+", name))
    return numbers or (0,)


def _candidate_app_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    directories = [entry for entry in root.iterdir() if entry.is_dir()]
    return sorted(directories, key=lambda entry: version_key(entry.name), reverse=True)


def discover_ffmpeg(
    *,
    ffmpeg_path: str | os.PathLike[str] | None = None,
    ffprobe_path: str | os.PathLike[str] | None = None,
    capcut_root: str | os.PathLike[str] | None = None,
) -> FFmpegTools:
    """Return verified FFmpeg tools.

    Explicit executable paths always win. Otherwise the newest CapCut
    installation containing both executables is used.
    """

    if ffmpeg_path or ffprobe_path:
        if not (ffmpeg_path and ffprobe_path):
            raise FFmpegNotFoundError(
                "Provide both --ffmpeg and --ffprobe, or neither."
            )
        ffmpeg = Path(ffmpeg_path).expanduser().resolve()
        ffprobe = Path(ffprobe_path).expanduser().resolve()
        for executable in (ffmpeg, ffprobe):
            if not executable.is_file():
                raise FFmpegNotFoundError(f"Executable not found: {executable}")
        return FFmpegTools(
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            ffmpeg_version=_run_version(ffmpeg),
            ffprobe_version=_run_version(ffprobe),
        )

    if capcut_root is not None:
        root = Path(capcut_root).expanduser()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data:
            raise FFmpegNotFoundError(
                "LOCALAPPDATA is not set; pass --ffmpeg and --ffprobe explicitly."
            )
        root = Path(local_app_data) / "CapCut" / "Apps"

    problems: list[str] = []
    for app_dir in _candidate_app_dirs(root):
        ffmpeg = app_dir / "ffmpeg.exe"
        ffprobe = app_dir / "ffprobe.exe"
        if not (ffmpeg.is_file() and ffprobe.is_file()):
            problems.append(f"{app_dir.name}: missing ffmpeg.exe or ffprobe.exe")
            continue
        try:
            return FFmpegTools(
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                ffmpeg_version=_run_version(ffmpeg),
                ffprobe_version=_run_version(ffprobe),
            )
        except FFmpegNotFoundError as exc:
            problems.append(f"{app_dir.name}: {exc}")

    # Fall back to a normal installation on PATH (portable machines, CI).
    import shutil

    path_ffmpeg = shutil.which("ffmpeg")
    path_ffprobe = shutil.which("ffprobe")
    if path_ffmpeg and path_ffprobe:
        try:
            return FFmpegTools(
                ffmpeg=Path(path_ffmpeg),
                ffprobe=Path(path_ffprobe),
                ffmpeg_version=_run_version(Path(path_ffmpeg)),
                ffprobe_version=_run_version(Path(path_ffprobe)),
            )
        except FFmpegNotFoundError as exc:
            problems.append(f"PATH: {exc}")
    else:
        problems.append("PATH: ffmpeg/ffprobe not found")

    detail = "; ".join(problems) if problems else "no CapCut installations found"
    raise FFmpegNotFoundError(
        f"No working FFmpeg/FFprobe pair under {root} ({detail}). "
        "Install CapCut or FFmpeg, or pass --ffmpeg/--ffprobe explicitly."
    )
