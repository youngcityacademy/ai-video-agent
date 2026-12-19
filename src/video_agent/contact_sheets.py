"""Build one labelled contact sheet per video.

Frames are extracted one at a time with FFmpeg, assembled with Pillow and
all temporary files are removed afterwards. No whole video is ever loaded
into memory.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


class ContactSheetError(RuntimeError):
    """Raised when no contact sheet can be produced for one video."""


MAX_FRAMES = 12
MAX_THUMB_WIDTH = 320
CELL_HEIGHT = 180
LABEL_HEIGHT = 18
BACKGROUND = (16, 16, 16)
LABEL_COLOUR = (235, 235, 235)


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def frame_timestamps(duration: float | None, max_frames: int = MAX_FRAMES) -> tuple[float, ...]:
    """Pick evenly spaced timestamps, never more than ``max_frames``.

    Short videos get one frame per second (minimum two); longer ones get
    exactly ``max_frames`` evenly spread samples.
    """

    if duration is None or duration <= 0 or max_frames <= 0:
        return ()
    count = min(max_frames, max(2, math.ceil(duration)))
    return tuple(duration * (index + 0.5) / count for index in range(count))


def format_timestamp(seconds: float) -> str:
    minutes, remainder = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes):02d}:{remainder:04.1f}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise ContactSheetError(f"Could not find a free filename near {path}")


def _extract_frame(
    ffmpeg: Path,
    video: Path,
    timestamp: float,
    destination: Path,
) -> bool:
    command = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{timestamp:.3f}",
        "-i",
        str(video),
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-vf",
        f"scale={MAX_THUMB_WIDTH}:-2",
        "-q:v",
        "3",
        "-y",
        str(destination),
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
    return (
        proc.returncode == 0
        and destination.is_file()
        and destination.stat().st_size > 0
    )


def _grid_columns(count: int) -> int:
    if count > 4:
        return 3
    if count > 1:
        return 2
    return 1


def generate_contact_sheet(
    ffmpeg: Path,
    video_path: str | Path,
    output_path: str | Path,
    duration: float | None,
    *,
    max_frames: int = MAX_FRAMES,
) -> Path:
    """Create a contact sheet and return its final path.

    An existing sheet is never overwritten: a numbered variant is used.
    """

    video = Path(video_path)
    if not video.is_file():
        raise ContactSheetError(f"Video not found: {video}")

    timestamps = frame_timestamps(duration, max_frames)
    if not timestamps:
        raise ContactSheetError(f"{video.name}: no usable duration for frame sampling")

    requested = Path(output_path)
    requested.parent.mkdir(parents=True, exist_ok=True)
    target = _unique_path(requested)

    frames: list[tuple[float, Image.Image]] = []
    with tempfile.TemporaryDirectory(prefix="video_agent_") as temporary:
        temp_dir = Path(temporary)
        for index, timestamp in enumerate(timestamps):
            frame_path = temp_dir / f"frame_{index:02d}.jpg"
            if not _extract_frame(ffmpeg, video, timestamp, frame_path):
                continue
            with Image.open(frame_path) as image:
                frames.append((timestamp, image.convert("RGB")))

        if not frames:
            raise ContactSheetError(f"{video.name}: no decodable frames")

        columns = _grid_columns(len(frames))
        rows = math.ceil(len(frames) / columns)
        cell_height = CELL_HEIGHT + LABEL_HEIGHT
        sheet = Image.new(
            "RGB",
            (columns * MAX_THUMB_WIDTH, rows * cell_height),
            BACKGROUND,
        )
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default()

        for index, (timestamp, thumbnail) in enumerate(frames):
            thumbnail.thumbnail((MAX_THUMB_WIDTH, CELL_HEIGHT))
            column, row = index % columns, index // columns
            x = column * MAX_THUMB_WIDTH + (MAX_THUMB_WIDTH - thumbnail.width) // 2
            y = row * cell_height + (CELL_HEIGHT - thumbnail.height) // 2
            sheet.paste(thumbnail, (x, y))
            draw.text(
                (column * MAX_THUMB_WIDTH + 4, row * cell_height + CELL_HEIGHT + 3),
                format_timestamp(timestamp),
                fill=LABEL_COLOUR,
                font=font,
            )
            image.close()

        try:
            sheet.save(target, format="JPEG", quality=88)
        finally:
            sheet.close()

    return target
