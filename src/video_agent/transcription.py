"""Local speech transcription with faster-whisper (tiny.en, CPU, int8).

Audio is decoded by FFmpeg straight into float32 samples for Whisper, so the
incompatible PyAV audio loader is never used. The model is loaded lazily -
importing this module never loads or downloads anything.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.manifest import new_job_id

SAMPLE_RATE = 16000
#: Peak below which audio is considered too quiet to transcribe as-is.
QUIET_PEAK = 0.05
#: Target peak after amplification.
TARGET_PEAK = 0.9
#: Never amplify more than this (it would only raise noise).
MAX_GAIN = 60.0
DEFAULT_MODEL = "tiny.en"
DEFAULT_THREADS = 2
DEFAULT_COMPUTE_TYPE = "int8"
DEFAULT_LANGUAGE = "en"
MODEL_DIR_ENV = "VIDEO_AGENT_MODEL_DIR"


class TranscriptionError(RuntimeError):
    """Raised when the transcription engine cannot run at all."""


# Flag thresholds: indicators, NOT probabilities of correctness.
HIGH_NO_SPEECH = 0.6
LOW_CONFIDENCE_LOGPROB = -1.0
HIGH_COMPRESSION_RATIO = 2.4


@dataclass(frozen=True)
class TranscriptSegment:
    """One Whisper segment, relative to the start of its clip."""

    id: int
    start: float
    end: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    flags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "avg_logprob": self.avg_logprob,
            "no_speech_prob": self.no_speech_prob,
            "compression_ratio": self.compression_ratio,
            "flags": list(self.flags),
        }


@dataclass(frozen=True)
class ClipTranscript:
    """Structured transcription record for one clip."""

    clip_id: str
    clip_index: int | None
    source_path: str
    language: str | None
    duration: float | None
    text: str
    segments: tuple[TranscriptSegment, ...]
    start_time: float | None
    end_time: float | None
    status: str  # success | skipped | failed
    error: str | None = None
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "clip_id": self.clip_id,
            "clip_index": self.clip_index,
            "source_path": self.source_path,
            "language": self.language,
            "duration": self.duration,
            "text": self.text,
            "segments": [segment.to_dict() for segment in self.segments],
            "start_time": self.start_time,
            "end_time": self.end_time,
            "status": self.status,
            "error": self.error,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class TranscriptDocument:
    """One transcription job over an EDL's clips."""

    job_id: str
    source_edl: str
    engine: dict[str, object]
    clips: tuple[ClipTranscript, ...]

    def summary(self) -> dict[str, int]:
        counts = {"requested": len(self.clips), "succeeded": 0, "skipped": 0, "failed": 0}
        for clip in self.clips:
            counts["succeeded" if clip.status == "success" else clip.status] += 1
        return counts

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "job_id": self.job_id,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source_edl": self.source_edl,
            "engine": self.engine,
            "summary": self.summary(),
            "clips": [clip.to_dict() for clip in self.clips],
        }


def default_model_dir() -> Path:
    """Project-local model cache, overridable with VIDEO_AGENT_MODEL_DIR."""

    override = os.environ.get(MODEL_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[2] / "models" / "faster-whisper"


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def first_audio_codec(ffprobe: Path, source: str | Path) -> str | None:
    """Return the first audio codec name, None if there is no audio stream.

    Unlike the M1 video probe this accepts audio-only files (e.g. WAV).
    """

    command = [
        str(ffprobe), "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1", str(source),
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
    except (OSError, subprocess.SubprocessError) as exc:
        raise TranscriptionError(f"FFprobe could not run: {exc}") from exc
    if proc.returncode != 0:
        lines = [line for line in (proc.stderr or "").strip().splitlines() if line.strip()]
        reason = lines[-1] if lines else f"exit code {proc.returncode}"
        raise TranscriptionError(f"Cannot read media file: {reason}")
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    return lines[0] if lines else None


def extract_audio(ffmpeg: Path, source: str | Path) -> np.ndarray:
    """Decode the first audio stream to 16 kHz mono float32 with FFmpeg."""

    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            timeout=600,
            check=False,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TranscriptionError(f"FFmpeg could not run: {exc}") from exc
    if proc.returncode != 0:
        stderr = (proc.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
        reason = stderr[-1] if stderr else f"exit code {proc.returncode}"
        raise TranscriptionError(f"FFmpeg could not extract audio: {reason}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def condition_audio(samples: np.ndarray) -> tuple[np.ndarray, str | None]:
    """Amplify genuinely quiet audio so VAD and Whisper can hear it.

    Only applies below ``QUIET_PEAK``, caps the gain and clips the result.
    Returns the (possibly) conditioned samples plus an honest note.
    """

    if samples.size == 0:
        return samples, None
    peak = float(np.abs(samples).max())
    if peak <= 0.0 or peak >= QUIET_PEAK:
        return samples, None
    gain = min(TARGET_PEAK / peak, MAX_GAIN)
    conditioned = np.clip(samples * gain, -1.0, 1.0)
    return conditioned, (
        f"audio was very quiet (peak {peak:.4f}); "
        f"amplified {gain:.1f}x before transcription"
    )


def _whisper_model_class():
    from faster_whisper import WhisperModel

    return WhisperModel


def create_model(
    model_name: str = DEFAULT_MODEL,
    *,
    model_dir: str | Path | None = None,
    threads: int = DEFAULT_THREADS,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
):
    """Load the faster-whisper model lazily (CPU, int8 by default)."""

    try:
        whisper_model = _whisper_model_class()
    except ImportError as exc:
        raise TranscriptionError(
            "faster-whisper is not installed in this Python environment."
        ) from exc
    directory = Path(model_dir).expanduser() if model_dir else default_model_dir()
    try:
        return whisper_model(
            model_name,
            device="cpu",
            compute_type=compute_type,
            cpu_threads=threads,
            download_root=str(directory),
        )
    except Exception as exc:  # noqa: BLE001 - surface any engine failure
        raise TranscriptionError(
            f"Could not load the transcription model {model_name!r}: {exc}"
        ) from exc


def vad_available() -> tuple[bool, str | None]:
    """Check the bundled Silero VAD can initialize (offline, no download)."""

    try:
        from faster_whisper.vad import get_vad_model

        get_vad_model()
        return True, None
    except Exception as exc:  # noqa: BLE001 - report any VAD problem
        return False, f"VAD unavailable: {exc}"


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def transcribe_samples(
    model,
    samples: np.ndarray,
    *,
    language: str = DEFAULT_LANGUAGE,
    vad: bool = True,
) -> tuple[list[TranscriptSegment], object, list[str]]:
    """Run one Whisper pass over decoded samples.

    Returns validated segments, the engine info object and warnings.
    Empty/invalid segments are dropped with a warning; uncertain segments
    are kept but flagged (flags are indicators, not probabilities).
    """

    kwargs: dict[str, object] = {"language": language, "beam_size": 5}
    if vad:
        kwargs["vad_filter"] = True
    else:
        kwargs["vad_filter"] = False
    segment_iter, info = model.transcribe(samples, **kwargs)

    duration = samples.size / SAMPLE_RATE
    segments: list[TranscriptSegment] = []
    warnings: list[str] = []
    previous_text: str | None = None
    for index, segment in enumerate(segment_iter):
        text = (segment.text or "").strip()
        if not text:
            warnings.append(f"segment {index}: empty text dropped")
            continue
        start = _finite(getattr(segment, "start", None))
        end = _finite(getattr(segment, "end", None))
        if start is None or end is None:
            warnings.append(f"segment {index}: invalid timestamps dropped")
            continue
        clamped_start = max(0.0, start)
        clamped_end = min(end, duration)
        if clamped_end <= clamped_start:
            warnings.append(f"segment {index}: non-positive duration dropped")
            continue
        if (clamped_start, clamped_end) != (start, round(end, 6)):
            warnings.append(f"segment {index}: timestamps clamped to the clip")

        avg_logprob = _finite(getattr(segment, "avg_logprob", None))
        no_speech = _finite(getattr(segment, "no_speech_prob", None))
        compression = _finite(getattr(segment, "compression_ratio", None))
        flags: list[str] = []
        if no_speech is not None and no_speech >= HIGH_NO_SPEECH:
            flags.append("high_no_speech")
        if avg_logprob is not None and avg_logprob <= LOW_CONFIDENCE_LOGPROB:
            flags.append("low_confidence")
        if compression is not None and compression >= HIGH_COMPRESSION_RATIO:
            flags.append("high_compression")
        normalized = re.sub(r"\W+", " ", text.lower()).strip()
        if previous_text is not None and normalized == previous_text:
            flags.append("repeated_text")
        previous_text = normalized

        segments.append(
            TranscriptSegment(
                id=index,
                start=round(clamped_start, 3),
                end=round(clamped_end, 3),
                text=text,
                avg_logprob=round(avg_logprob, 3) if avg_logprob is not None else None,
                no_speech_prob=round(no_speech, 3) if no_speech is not None else None,
                compression_ratio=round(compression, 3) if compression is not None else None,
                flags=tuple(flags),
            )
        )
    return segments, info, warnings


def transcribe_clip(
    model,
    tools: FFmpegTools,
    *,
    clip_id: str,
    clip_index: int | None,
    source_path: str | Path,
    language: str = DEFAULT_LANGUAGE,
    vad: bool = True,
) -> ClipTranscript:
    """Transcribe one clip; every outcome is returned, never discarded."""

    source = Path(source_path)

    def record(status: str, error: str | None = None, **fields) -> ClipTranscript:
        return ClipTranscript(
            clip_id=clip_id,
            clip_index=clip_index,
            source_path=str(source),
            language=fields.get("language"),
            duration=fields.get("duration"),
            text=fields.get("text", ""),
            segments=tuple(fields.get("segments", ())),
            start_time=fields.get("start_time"),
            end_time=fields.get("end_time"),
            status=status,
            error=error,
            warnings=tuple(fields.get("warnings", ())),
        )

    if not source.is_file():
        return record("failed", f"Clip not found: {source}")
    try:
        codec = first_audio_codec(tools.ffprobe, source)
    except TranscriptionError as exc:
        return record("failed", str(exc))
    if codec is None:
        return record("skipped", "Clip has no audio stream")
    try:
        samples = extract_audio(tools.ffmpeg, source)
    except TranscriptionError as exc:
        return record("failed", str(exc))
    if samples.size == 0:
        return record("skipped", "No audio samples decoded")
    warnings: list[str] = []
    samples, conditioning_note = condition_audio(samples)
    if conditioning_note:
        warnings.append(conditioning_note)
    duration = round(samples.size / SAMPLE_RATE, 3)
    try:
        segments, stt_info, segment_warnings = transcribe_samples(
            model, samples, language=language, vad=vad
        )
        warnings.extend(segment_warnings)
    except Exception as exc:  # noqa: BLE001 - one bad clip must not kill the job
        if not vad:
            return record(
                "failed", f"Transcription failed: {exc}",
                duration=duration, warnings=warnings,
            )
        # A VAD problem must not discard otherwise transcribable audio.
        try:
            segments, stt_info, segment_warnings = transcribe_samples(
                model, samples, language=language, vad=False
            )
        except Exception as retry_exc:  # noqa: BLE001
            return record(
                "failed", f"Transcription failed: {retry_exc}",
                duration=duration, warnings=warnings,
            )
        warnings.append(f"VAD transcription failed; retried without VAD: {exc}")
        warnings.extend(segment_warnings)

    detected = getattr(stt_info, "language", None)
    if not segments:
        return record(
            "skipped", "No speech detected",
            duration=duration, language=detected, warnings=warnings,
        )
    return record(
        "success",
        duration=duration,
        language=detected,
        text=" ".join(segment.text for segment in segments).strip(),
        segments=segments,
        start_time=segments[0].start,
        end_time=segments[-1].end,
        warnings=warnings,
    )


def transcribe_plan(
    plan,
    tools: FFmpegTools,
    model,
    *,
    model_name: str = DEFAULT_MODEL,
    language: str = DEFAULT_LANGUAGE,
    vad: bool = True,
    progress: Callable[[ClipTranscript], None] | None = None,
) -> TranscriptDocument:
    """Transcribe every clip of an M4 assembly plan (M3 EDL) in order."""

    vad_enabled, vad_reason = False, None
    if vad:
        vad_enabled, vad_reason = vad_available()

    records: dict[int, ClipTranscript] = {}
    for clip in plan.clips:
        result = transcribe_clip(
            model,
            tools,
            clip_id=f"clip_{clip.clip_index:03d}",
            clip_index=clip.clip_index,
            source_path=clip.path,
            language=language,
            vad=vad_enabled,
        )
        records[clip.clip_index] = result
        if progress is not None:
            progress(result)
    for skipped in plan.skipped:
        records[skipped.clip_index] = ClipTranscript(
            clip_id=f"clip_{skipped.clip_index:03d}",
            clip_index=skipped.clip_index,
            source_path="",
            language=None,
            duration=None,
            text="",
            segments=(),
            start_time=None,
            end_time=None,
            status="skipped",
            error=f"M3 clip failed: {skipped.error or 'unknown error'}",
        )
    ordered = tuple(records[index] for index in sorted(records))
    return TranscriptDocument(
        job_id=new_job_id(),
        source_edl=str(plan.edl_path),
        engine={
            "name": "faster-whisper",
            "model": model_name,
            "device": "cpu",
            "compute_type": DEFAULT_COMPUTE_TYPE,
            "threads": DEFAULT_THREADS,
            "language": language,
            "vad": {
                "requested": vad,
                "enabled": vad_enabled,
                "reason": vad_reason,
            },
        },
        clips=ordered,
    )
