"""Deterministic visual structure analysis for one video.

Measures only what pixels prove: scene boundaries from sampled-frame
differences, black/near-black intervals, possible frozen stretches,
representative frames and continuity between scenes. It never claims to
recognize objects, people or meaning.

Frames are decoded by FFmpeg one at a time into a temporary folder inside the
job directory, analysed with Pillow/NumPy and cleaned up afterwards.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.media_scanner import parse_frame_rate

DEFAULT_INTERVAL = 1.0
DEFAULT_MAX_FRAMES = 120
DEFAULT_THUMB_WIDTH = 320
DEFAULT_SCENE_THRESHOLD = 0.35
DEFAULT_MIN_SCENE = 1.0
DEFAULT_BLACK_THRESHOLD = 24.0
DEFAULT_DARK_REVIEW = 48.0
COMPLETE_BLACK_LUMA = 8.0
COMPLETE_BLACK_MAX = 40
DEFAULT_FREEZE_DIFF = 1.5
DEFAULT_FREEZE_MIN = 2.0
SIMILAR_SCENE = 0.10
STRONG_DISCONTINUITY = 0.60
LARGE_BRIGHTNESS_DELTA = 60.0
HISTOGRAM_BINS = 16


class VisualAnalysisError(RuntimeError):
    """Raised when a video cannot be inspected or sampled."""


@dataclass(frozen=True)
class VisualMedia:
    """Everything reliable that FFprobe said about one video."""

    source_path: str
    size_bytes: int
    duration: float
    width: int
    height: int
    frame_rate: float | None
    average_frame_rate: float | None
    variable_frame_rate: bool
    video_codec: str | None
    pixel_format: str | None
    frame_count: int | None
    rotation: int
    has_audio: bool
    audio_codec: str | None
    audio_duration: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_path": self.source_path,
            "size_bytes": self.size_bytes,
            "duration_seconds": self.duration,
            "width": self.width,
            "height": self.height,
            "frame_rate": self.frame_rate,
            "average_frame_rate": self.average_frame_rate,
            "variable_frame_rate": self.variable_frame_rate,
            "video_codec": self.video_codec,
            "pixel_format": self.pixel_format,
            "frame_count": self.frame_count,
            "rotation": self.rotation,
            "has_audio": self.has_audio,
            "audio_codec": self.audio_codec,
            "audio_duration_seconds": self.audio_duration,
        }


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _float(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def inspect_video(ffprobe: Path, path: str | Path) -> VisualMedia:
    """Read media metadata through FFprobe, rejecting unusable inputs."""

    source = Path(path)
    if not source.is_file():
        raise VisualAnalysisError(f"Video not found: {source}")
    if source.stat().st_size == 0:
        raise VisualAnalysisError(f"Video is empty (0 bytes): {source}")

    command = [
        str(ffprobe), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(source),
    ]
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, timeout=120, check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise VisualAnalysisError(f"FFprobe could not run: {exc}") from exc
    if proc.returncode != 0:
        lines = [line for line in (proc.stderr or "").strip().splitlines() if line.strip()]
        reason = lines[-1] if lines else f"exit code {proc.returncode}"
        raise VisualAnalysisError(f"Unreadable video {source.name}: {reason}")
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise VisualAnalysisError("FFprobe returned invalid JSON.") from exc

    streams = payload.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    if video is None:
        raise VisualAnalysisError(f"No video stream in {source.name}.")
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    container = payload.get("format") or {}

    duration = _float(container.get("duration")) or _float(video.get("duration"))
    if duration is None or duration <= 0:
        raise VisualAnalysisError(f"Video has no valid duration: {source.name}")
    width, height = _int(video.get("width")), _int(video.get("height"))
    if not width or not height or width <= 0 or height <= 0:
        raise VisualAnalysisError(f"Video has no valid dimensions: {source.name}")

    rotation = 0
    for side_data in video.get("side_data_list") or []:
        if isinstance(side_data, dict) and "rotation" in side_data:
            rotation = int(_float(side_data.get("rotation")) or 0)
    tags = video.get("tags") or {}
    if not rotation and tags.get("rotate"):
        rotation = int(_float(tags.get("rotate")) or 0)

    rate = parse_frame_rate(video.get("r_frame_rate"))
    average_rate = parse_frame_rate(video.get("avg_frame_rate"))
    variable = bool(
        rate and average_rate and abs(rate - average_rate) > max(0.01, rate * 0.005)
    )

    return VisualMedia(
        source_path=str(source.resolve()),
        size_bytes=source.stat().st_size,
        duration=round(duration, 3),
        width=width,
        height=height,
        frame_rate=rate,
        average_frame_rate=average_rate,
        variable_frame_rate=variable,
        video_codec=video.get("codec_name"),
        pixel_format=video.get("pix_fmt"),
        frame_count=_int(video.get("nb_frames")),
        rotation=rotation,
        has_audio=audio is not None,
        audio_codec=audio.get("codec_name") if audio else None,
        audio_duration=round(_float(audio.get("duration")) or 0.0, 3)
        if audio and _float(audio.get("duration"))
        else None,
    )


@dataclass(frozen=True)
class SampledFrame:
    """One analysed frame (kept in memory, not on disk)."""

    index: int
    timestamp: float
    path: str
    brightness: float
    max_luma: int
    histogram: tuple[float, ...]
    difference: float | None = None  # mean abs pixel diff vs the previous frame


def _frame_metrics(image_path: Path) -> tuple[float, int, tuple[float, ...], np.ndarray]:
    with Image.open(image_path) as image:
        gray = np.asarray(image.convert("L"), dtype=np.uint8)
    brightness = round(float(gray.mean()), 2)
    histogram, _ = np.histogram(gray, bins=HISTOGRAM_BINS, range=(0, 256))
    normalized = tuple(
        round(float(value) / gray.size, 4) for value in histogram
    )
    return brightness, int(np.max(gray)), normalized, gray


def histogram_distance(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    """Total-variation distance between two normalized histograms (0..1)."""

    return round(0.5 * sum(abs(a - b) for a, b in zip(left, right, strict=True)), 4)


def frame_change(previous: SampledFrame, current: SampledFrame) -> float:
    """Combined 0..1 visual difference between two sampled frames."""

    histogram = histogram_distance(previous.histogram, current.histogram)
    brightness = min(abs(previous.brightness - current.brightness) / 255.0, 1.0)
    return round(0.7 * histogram + 0.3 * brightness, 4)


def sample_frames(
    tools: FFmpegTools,
    media: VisualMedia,
    frames_dir: Path,
    *,
    interval: float,
    max_frames: int,
    thumb_width: int,
) -> tuple[list[SampledFrame], list[str]]:
    """Decode at most ``max_frames`` frames, one interval apart, into frames_dir."""

    if interval <= 0:
        raise VisualAnalysisError("The sampling interval must be positive.")
    frames_dir.mkdir(parents=True, exist_ok=True)
    rate = 1.0 / interval
    command = [
        str(tools.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", media.source_path,
        "-vf", f"fps={rate:.6f},scale={thumb_width}:-2",
        "-frames:v", str(max_frames),
        "-q:v", "3",
        str(frames_dir / "frame_%05d.jpg"),
    ]
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, timeout=1800, check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise VisualAnalysisError(f"FFmpeg could not sample frames: {exc}") from exc

    warnings: list[str] = []
    if proc.returncode != 0:
        lines = [line for line in (proc.stderr or "").strip().splitlines() if line.strip()]
        reason = lines[-1] if lines else f"exit code {proc.returncode}"
        raise VisualAnalysisError(f"Frame sampling failed: {reason}")

    extracted = sorted(frames_dir.glob("frame_*.jpg"))
    if not extracted:
        raise VisualAnalysisError("No frames could be decoded from this video.")

    frames: list[SampledFrame] = []
    previous_gray: np.ndarray | None = None
    for index, image_path in enumerate(extracted):
        timestamp = round(min(index * interval, media.duration), 3)
        try:
            brightness, max_luma, histogram, gray = _frame_metrics(image_path)
        except (OSError, ValueError) as exc:
            warnings.append(f"Frame {index} at {timestamp}s could not be analysed: {exc}")
            continue
        difference = None
        if previous_gray is not None and previous_gray.shape == gray.shape:
            difference = round(
                float(np.mean(np.abs(gray.astype(np.int16) - previous_gray.astype(np.int16)))), 3
            )
        previous_gray = gray
        frames.append(
            SampledFrame(
                index=index,
                timestamp=timestamp,
                path=str(image_path),
                brightness=brightness,
                max_luma=max_luma,
                histogram=histogram,
                difference=difference,
            )
        )
    expected = min(max_frames, max(1, math.ceil(media.duration / interval)))
    if len(frames) < expected:
        warnings.append(
            f"Only {len(frames)} of about {expected} expected frames were decoded."
        )
    return frames, warnings


def detect_scenes(
    frames: list[SampledFrame],
    duration: float,
    *,
    threshold: float,
    min_scene: float,
) -> dict[str, Any]:
    """Group frames into scenes at strong sampled-frame changes."""

    boundaries: list[dict[str, Any]] = []
    last_boundary = 0.0
    for previous, current in zip(frames, frames[1:], strict=False):
        score = frame_change(previous, current)
        if score < threshold * 0.8:
            continue
        classification = (
            "strong" if score >= threshold * 2
            else "moderate" if score >= threshold * 1.5
            else "weak" if score >= threshold
            else "uncertain"
        )
        if score < threshold:
            boundaries.append(
                {
                    "timestamp": current.timestamp,
                    "score": score,
                    "classification": "uncertain",
                    "accepted": False,
                    "reason": "below threshold - possible but unconfirmed change",
                }
            )
            continue
        if current.timestamp - last_boundary < min_scene:
            boundaries.append(
                {
                    "timestamp": current.timestamp,
                    "score": score,
                    "classification": classification,
                    "accepted": False,
                    "reason": "inside the minimum scene duration",
                }
            )
            continue
        last_boundary = current.timestamp
        boundaries.append(
            {
                "timestamp": current.timestamp,
                "score": score,
                "classification": classification,
                "accepted": True,
                "reason": "sampled-frame change above threshold",
            }
        )

    accepted = [0.0] + [b["timestamp"] for b in boundaries if b["accepted"]]
    if accepted[-1] < duration:
        accepted.append(duration)
    scenes = []
    for index, (start, end) in enumerate(zip(accepted, accepted[1:], strict=False)):
        if end - start <= 0:
            continue
        scene_frames = [
            frame for frame in frames if start <= frame.timestamp < end or (
                index == len(accepted) - 2 and frame.timestamp == end
            )
        ]
        scenes.append(
            {
                "scene_index": index,
                "start": round(float(start), 3),
                "end": round(float(end), 3),
                "duration": round(float(end) - float(start), 3),
                "frame_indices": [frame.index for frame in scene_frames],
                "mean_brightness": round(
                    float(np.mean([f.brightness for f in scene_frames])), 2
                ) if scene_frames else None,
                "entry_score": next(
                    (b["score"] for b in boundaries
                     if b["accepted"] and abs(b["timestamp"] - start) < 0.001),
                    0.0,
                ),
            }
        )
    return {"boundaries": boundaries, "scenes": scenes}


def detect_black_intervals(
    frames: list[SampledFrame],
    duration: float,
    *,
    interval: float,
    black_threshold: float,
    dark_review: float,
) -> list[dict[str, Any]]:
    """Group dark sampled frames into measured black/near-black intervals."""

    findings: list[dict[str, Any]] = []

    def classify(frame: SampledFrame) -> str | None:
        if frame.brightness <= COMPLETE_BLACK_LUMA and frame.max_luma <= COMPLETE_BLACK_MAX:
            return "complete_black"
        if frame.brightness <= black_threshold:
            return "near_black"
        if frame.brightness <= dark_review:
            return "dark_review"
        return None

    run: list[SampledFrame] = []
    run_class: str | None = None
    for frame in frames + [None]:  # sentinel flushes the run
        current = classify(frame) if frame is not None else None
        if frame is not None and current in ("complete_black", "near_black"):
            if run and current != run_class:
                _flush_black(findings, run, run_class, frames, duration, interval,
                             black_threshold, dark_review)
                run = []
            run.append(frame)
            run_class = current
            continue
        if run:
            _flush_black(findings, run, run_class, frames, duration, interval,
                         black_threshold, dark_review)
            run = []
            run_class = None
        if frame is not None and current == "dark_review":
            findings.append(
                {
                    "start": frame.timestamp,
                    "end": round(min(frame.timestamp + interval, duration), 3),
                    "duration": round(min(interval, duration - frame.timestamp), 3),
                    "classification": "dark_questionable",
                    "extent": "brief",
                    "threshold": dark_review,
                    "measurements": {
                        "mean_luma": frame.brightness,
                        "max_luma": frame.max_luma,
                    },
                    "confidence": "low",
                    "note": "Dark footage, not black - low light, dark product shot or a fade.",
                }
            )
    return findings


def _flush_black(
    findings: list[dict[str, Any]],
    run: list[SampledFrame],
    run_class: str | None,
    frames: list[SampledFrame],
    duration: float,
    interval: float,
    black_threshold: float,
    dark_review: float,
) -> None:
    start = run[0].timestamp
    end = round(min(run[-1].timestamp + interval, duration), 3)
    span = round(end - start, 3)
    before = next((f for f in reversed(frames) if f.timestamp < start), None)
    after = next((f for f in frames if f.timestamp >= end), None)
    fade = (
        before is not None and after is not None
        and before.brightness > dark_review and after.brightness > dark_review
        and abs(before.brightness - after.brightness) < 40
    )
    findings.append(
        {
            "start": start,
            "end": end,
            "duration": span,
            "classification": run_class,
            "extent": "extended" if span >= 1.0 else "brief",
            "threshold": black_threshold,
            "measurements": {
                "min_mean_luma": min(frame.brightness for frame in run),
                "max_mean_luma": max(frame.brightness for frame in run),
                "max_pixel_luma": max(frame.max_luma for frame in run),
                "samples": len(run),
            },
            "confidence": "high" if run_class == "complete_black" and len(run) >= 2
            else "medium",
            "note": "Possibly a fade in/out." if fade else "",
        }
    )


def detect_freeze_candidates(
    frames: list[SampledFrame],
    duration: float,
    *,
    freeze_diff: float,
    freeze_min: float,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Find runs of visually identical samples that may be a frozen picture."""

    warnings: list[str] = []
    findings: list[dict[str, Any]] = []
    run_start: float | None = None
    run_max_diff = 0.0
    run_samples = 0
    run_pairs = 0
    for previous, current in zip(frames, frames[1:], strict=False):
        diff = current.difference if current.difference is not None else 255.0
        if diff <= freeze_diff:
            if run_start is None:
                run_start = previous.timestamp
                run_max_diff = diff
                run_samples = 1
                run_pairs = 0
            run_max_diff = max(run_max_diff, diff)
            run_pairs += 1
            run_samples += 1
        else:
            if run_start is not None:
                _flush_freeze(findings, warnings, run_start, previous.timestamp,
                              run_samples, run_pairs, run_max_diff, freeze_min)
            run_start = None
    if run_start is not None:
        _flush_freeze(findings, warnings, run_start, frames[-1].timestamp,
                      run_samples, run_pairs, run_max_diff, freeze_min)
    return findings, warnings


def _flush_freeze(
    findings: list[dict[str, Any]],
    warnings: list[str],
    start: float,
    end: float,
    samples: int,
    pairs: int,
    max_diff: float,
    freeze_min: float,
) -> None:
    span = round(end - start, 3)
    # Two sparse frames that merely look alike are never enough evidence.
    if pairs < 2:
        if span > 0:
            warnings.append(
                f"Two similar frames at {start}-{end}s: not enough evidence to call it a freeze."
            )
        return
    if span < freeze_min:
        return
    classification = "possible_freeze" if max_diff <= 0.5 else "extended_static_shot"
    findings.append(
        {
            "start": round(start, 3),
            "end": round(end, 3),
            "duration": span,
            "classification": classification,
            "max_mean_frame_difference": max_diff,
            "samples": samples,
            "confidence": "low",
            "note": "Similar sampled frames; confirm by watching the segment.",
        }
    )


def select_representatives(
    frames: list[SampledFrame],
    scenes: list[dict[str, Any]],
    *,
    max_per_scene: int,
    persistent_dir: Path,
) -> list[dict[str, Any]]:
    """Pick and persist representative frames for every scene."""

    persistent_dir.mkdir(parents=True, exist_ok=True)
    chosen: list[dict[str, Any]] = []
    by_index = {frame.index: frame for frame in frames}
    for scene in scenes:
        candidates = [
            by_index[index] for index in scene["frame_indices"] if index in by_index
        ]
        if not candidates:
            continue
        picks: list[tuple[SampledFrame, str]] = [(candidates[0], "first frame of the scene")]
        if max_per_scene > 1 and len(candidates) > 1:
            first = candidates[0]
            best = max(
                candidates[1:],
                key=lambda frame: histogram_distance(first.histogram, frame.histogram),
            )
            distance = histogram_distance(first.histogram, best.histogram)
            if distance >= 0.05:
                picks.append(
                    (best, f"most visually different frame in the scene (distance {distance})")
                )
        picks = picks[:max_per_scene]
        for number, (frame, reason) in enumerate(picks):
            source = Path(frame.path)
            if not source.is_file():
                continue
            target = persistent_dir / f"scene_{scene['scene_index']:03d}_{number}.jpg"
            if target.exists():
                continue
            shutil.copy2(source, target)
            chosen.append(
                {
                    "scene_index": scene["scene_index"],
                    "frame_index": frame.index,
                    "timestamp": frame.timestamp,
                    "path": str(target),
                    "reason": reason,
                    "brightness": frame.brightness,
                }
            )
    return chosen


def analyze_continuity(
    frames: list[SampledFrame], scenes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Evidence-based comparisons between adjacent scenes."""

    findings: list[dict[str, Any]] = []
    by_index = {frame.index: frame for frame in frames}
    for left, right in zip(scenes, scenes[1:], strict=False):
        left_frames = [by_index[i] for i in left["frame_indices"] if i in by_index]
        right_frames = [by_index[i] for i in right["frame_indices"] if i in by_index]
        if not left_frames or not right_frames:
            continue
        last, first = left_frames[-1], right_frames[0]
        distance = histogram_distance(last.histogram, first.histogram)
        delta = round(abs(last.brightness - first.brightness), 2)

        # Default arguments bind the loop values now: the helper must never
        # read a later iteration's variables.
        def note(
            category: str,
            explanation: str,
            confidence: str,
            action: str,
            *,
            left: dict = left,
            right: dict = right,
            first=first,
            distance: float = distance,
            delta: float = delta,
        ) -> None:
            findings.append(
                {
                    "category": category,
                    "scene_pair": [left["scene_index"], right["scene_index"]],
                    "start": first.timestamp,
                    "end": first.timestamp,
                    "measurements": {
                        "histogram_distance": distance,
                        "brightness_delta": delta,
                        "left_duration": left["duration"],
                        "right_duration": right["duration"],
                    },
                    "explanation": explanation,
                    "confidence": confidence,
                    "recommended_action": action,
                }
            )

        if delta >= LARGE_BRIGHTNESS_DELTA:
            note("large_brightness_change",
                 f"Mean brightness jumps by {delta:.1f} between scenes.",
                 "high", "Review the transition; it may be a fade or a lighting change.")
        if distance >= STRONG_DISCONTINUITY:
            note("strong_discontinuity",
                 f"Histogram distance {distance} indicates a hard visual change.",
                 "high", "Likely a real cut; check whether it is intentional.")
        elif distance <= SIMILAR_SCENE:
            note("similar_adjacent_scenes",
                 f"Histogram distance {distance} - the scenes look very similar.",
                 "medium", "Possibly a repetitive section; review for redundancy.")
    return findings


def cleanup_frames(frames_dir: Path) -> None:
    """Remove extracted frame files (best effort, never raises)."""

    try:
        if frames_dir.is_dir():
            shutil.rmtree(frames_dir)
    except OSError:
        pass


def analyze_video(
    tools: FFmpegTools,
    video_path: str | Path,
    work_dir: str | Path,
    *,
    interval: float = DEFAULT_INTERVAL,
    max_frames: int = DEFAULT_MAX_FRAMES,
    thumb_width: int = DEFAULT_THUMB_WIDTH,
    scene_threshold: float = DEFAULT_SCENE_THRESHOLD,
    min_scene: float = DEFAULT_MIN_SCENE,
    black_threshold: float = DEFAULT_BLACK_THRESHOLD,
    dark_review: float = DEFAULT_DARK_REVIEW,
    freeze_min: float = DEFAULT_FREEZE_MIN,
    max_representatives: int = 2,
) -> dict[str, Any]:
    """Run every visual pass and return the analysis sections."""

    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    started = time.perf_counter()
    media = inspect_video(tools.ffprobe, video_path)
    timings["inspection_seconds"] = round(time.perf_counter() - started, 3)

    frames_dir = work / "tmp_frames"
    started = time.perf_counter()
    try:
        frames, warnings = sample_frames(
            tools, media, frames_dir,
            interval=interval, max_frames=max_frames, thumb_width=thumb_width,
        )
        timings["sampling_seconds"] = round(time.perf_counter() - started, 3)

        started = time.perf_counter()
        scene_result = detect_scenes(
            frames, media.duration, threshold=scene_threshold, min_scene=min_scene
        )
        black = detect_black_intervals(
            frames, media.duration, interval=interval,
            black_threshold=black_threshold, dark_review=dark_review,
        )
        freezes, freeze_warnings = detect_freeze_candidates(
            frames, media.duration,
            freeze_diff=DEFAULT_FREEZE_DIFF, freeze_min=freeze_min,
        )
        warnings.extend(freeze_warnings)
        continuity = analyze_continuity(frames, scene_result["scenes"])
        timings["analysis_seconds"] = round(time.perf_counter() - started, 3)

        started = time.perf_counter()
        representatives = select_representatives(
            frames, scene_result["scenes"],
            max_per_scene=max_representatives,
            persistent_dir=work / "frames",
        )
        timings["representatives_seconds"] = round(time.perf_counter() - started, 3)
    finally:
        cleanup_frames(frames_dir)

    if media.variable_frame_rate:
        warnings.append(
            "Variable frame rate detected; timestamps come from FFmpeg's fps resampling."
        )
    if media.has_audio and media.audio_duration is None:
        warnings.append("Audio is present but its duration could not be read.")
    if media.frame_count is None:
        warnings.append("The frame count is not reported by this container.")

    return {
        "source": {"path": str(Path(video_path)), "resolved": media.source_path},
        "media": media.to_dict(),
        "sampling": {
            "interval_seconds": interval,
            "max_frames": max_frames,
            "thumb_width": thumb_width,
            "requested": min(max_frames, max(1, int(media.duration / interval) + 1)),
            "sampled": len(frames),
        },
        "frames": [
            {
                "index": frame.index,
                "timestamp": frame.timestamp,
                "brightness": frame.brightness,
                "max_luma": frame.max_luma,
                "histogram": list(frame.histogram),
                "difference_from_previous": frame.difference,
            }
            for frame in frames
        ],
        "scene_boundaries": scene_result["boundaries"],
        "scenes": scene_result["scenes"],
        "black_frames": black,
        "freeze_candidates": freezes,
        "representative_frames": representatives,
        "continuity": continuity,
        "warnings": warnings,
        "processing": timings,
    }
