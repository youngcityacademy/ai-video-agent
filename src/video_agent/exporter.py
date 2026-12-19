"""Package a completed pipeline job into a validated editor handoff.

Reads the M5b transcript/captions plus the M3 EDL and M4 assembly report,
validates everything, then builds an organized export directory atomically.
Source artifacts are only ever read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from video_agent.ffmpeg_manager import FFmpegTools
from video_agent.media_scanner import MediaInfo, MediaProbeError, probe_media

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DURATION_TOLERANCE_MIN = 1.0
DURATION_TOLERANCE_RATIO = 0.02
CAPTION_END_TOLERANCE = 0.5

_SRT_TIME = re.compile(
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
)
_VTT_TIME = re.compile(
    r"(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})"
)


class ExportError(ValueError):
    """Raised when a job cannot be exported or validated."""


@dataclass(frozen=True)
class ExportInputs:
    """Resolved source artifacts for one export."""

    job_id: str
    m5_root: Path
    video: Path
    srt: Path
    vtt: Path
    transcript: Path
    assembly_report: Path
    edl: Path
    caption_report: Path | None


@dataclass(frozen=True)
class Check:
    """One validation check result."""

    name: str
    status: str  # pass | warn | fail
    detail: str


@dataclass(frozen=True)
class ValidationResult:
    checks: tuple[Check, ...]

    @property
    def failed(self) -> list[Check]:
        return [check for check in self.checks if check.status == "fail"]

    @property
    def warnings(self) -> list[Check]:
        return [check for check in self.checks if check.status == "warn"]

    @property
    def status(self) -> str:
        if self.failed:
            return "failed"
        return "passed_with_warnings" if self.warnings else "passed"


@dataclass(frozen=True)
class ExportOutcome:
    """Result of a finalized export."""

    job_id: str
    package_dir: Path
    manifest_path: Path
    validation_path: Path
    validation: ValidationResult


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path: Path, what: str) -> dict:
    if not path.is_file():
        raise ExportError(f"{what} not found: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExportError(f"{what} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ExportError(f"{what} must contain a JSON object.")
    return document


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _clock(match: re.Match, group: int) -> float:
    hours = int(match.group(group) or 0)
    minutes = int(match.group(group + 1))
    seconds = int(match.group(group + 2))
    millis = int(match.group(group + 3))
    return round(hours * 3600 + minutes * 60 + seconds + millis / 1000, 3)


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    """Parse SubRip text; raises ExportError on malformed content."""

    cues: list[tuple[float, float, str]] = []
    blocks = re.split(r"\r?\n\r?\n+", text.strip())
    for number, block in enumerate(blocks, start=1):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].strip().isdigit():
            lines = lines[1:]
        if not lines:
            raise ExportError(f"SRT block {number} has no timing line.")
        match = _SRT_TIME.search(lines[0])
        if not match:
            raise ExportError(f"SRT block {number} has an invalid timing line.")
        start, end = _clock(match, 1), _clock(match, 5)
        if end <= start:
            raise ExportError(f"SRT block {number} ends before it starts.")
        text_lines = lines[1:]
        if not text_lines:
            raise ExportError(f"SRT block {number} has no text.")
        cues.append((start, end, "\n".join(text_lines)))
    if not cues:
        raise ExportError("SRT contains no cues.")
    return cues


def parse_vtt(text: str) -> list[tuple[float, float, str]]:
    """Parse WebVTT text; raises ExportError on malformed content."""

    lines = text.splitlines()
    if not lines or not lines[0].strip().startswith("WEBVTT"):
        raise ExportError("VTT must start with WEBVTT.")
    # Header metadata (Kind:, Language:, ...) lives before the first blank line.
    header_end = next(
        (index for index, line in enumerate(lines) if not line.strip()), len(lines)
    )
    body = "\n".join(lines[header_end:]).strip()
    cues: list[tuple[float, float, str]] = []
    for number, block in enumerate(re.split(r"\r?\n\r?\n+", body), start=1):
        block_lines = [line for line in block.splitlines() if line.strip()]
        if not block_lines:
            continue
        if block_lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        timing_index = 0
        if not _VTT_TIME.search(block_lines[0]):
            timing_index = 1
        if timing_index >= len(block_lines):
            raise ExportError(f"VTT block {number} has no timing line.")
        match = _VTT_TIME.search(block_lines[timing_index])
        if not match:
            raise ExportError(f"VTT block {number} has an invalid timing line.")
        start, end = _clock(match, 1), _clock(match, 5)
        if end <= start:
            raise ExportError(f"VTT block {number} ends before it starts.")
        text_lines = block_lines[timing_index + 1 :]
        if not text_lines:
            raise ExportError(f"VTT block {number} has no text.")
        cues.append((start, end, "\n".join(text_lines)))
    if not cues:
        raise ExportError("VTT contains no cues.")
    return cues


def resolve_export_inputs(
    job_id: str,
    *,
    m5_root: str | Path,
    assembly_report: str | Path | None = None,
) -> ExportInputs:
    """Locate every artifact of a completed M5b job by its job ID."""

    if not JOB_ID_RE.match(job_id):
        raise ExportError(f"Invalid job ID {job_id!r}.")
    root = Path(m5_root)
    transcript_path = root / "transcripts" / f"{job_id}.json"
    transcript = _read_json(transcript_path, "Transcript")
    srt = root / "captions" / f"{job_id}.srt"
    vtt = root / "captions" / f"{job_id}.vtt"
    caption_report = root / "reports" / f"{job_id}.caption.json"

    source_edl = transcript.get("source_edl")
    if not isinstance(source_edl, str) or not source_edl:
        raise ExportError("Transcript has no source_edl reference.")
    edl = Path(source_edl)
    if not edl.is_file():
        raise ExportError(f"EDL referenced by the transcript is missing: {edl}")

    if assembly_report is not None:
        report_path = Path(assembly_report).expanduser()
    elif caption_report.is_file():
        report_document = _read_json(caption_report, "Caption report")
        value = report_document.get("assembly_report")
        if not isinstance(value, str) or not value:
            raise ExportError("Caption report has no assembly_report reference.")
        report_path = Path(value)
    else:
        raise ExportError(
            "Caption report is missing; pass --assembly-report explicitly."
        )
    if not report_path.is_file():
        raise ExportError(f"Assembly report is missing: {report_path}")
    report_document = _read_json(report_path, "Assembly report")
    final_output = report_document.get("final_output")
    video_value = final_output.get("path") if isinstance(final_output, dict) else None
    if not isinstance(video_value, str) or not video_value:
        raise ExportError("Assembly report has no final_output.path.")
    video = Path(video_value)
    if not video.is_file():
        raise ExportError(f"Assembled video is missing: {video}")

    for label, path in (("SRT", srt), ("VTT", vtt)):
        if not path.is_file():
            raise ExportError(f"{label} captions are missing: {path}")

    return ExportInputs(
        job_id=job_id,
        m5_root=root,
        video=video,
        srt=srt,
        vtt=vtt,
        transcript=transcript_path,
        assembly_report=report_path,
        edl=edl,
        caption_report=caption_report if caption_report.is_file() else None,
    )


def _duration_check(
    info: MediaInfo, assembly: dict
) -> Check:
    final_output = assembly.get("final_output")
    expected = final_output.get("duration_seconds") if isinstance(final_output, dict) else None
    actual = info.duration_seconds
    if expected is None or actual is None:
        return Check(
            "video duration matches assembly metadata",
            "warn",
            "duration not recorded in one of the documents",
        )
    tolerance = max(DURATION_TOLERANCE_MIN, expected * DURATION_TOLERANCE_RATIO)
    if abs(actual - float(expected)) <= tolerance:
        return Check(
            "video duration matches assembly metadata", "pass",
            f"video {actual:.3f}s vs assembly {float(expected):.3f}s (tolerance {tolerance:.2f}s)",
        )
    return Check(
        "video duration matches assembly metadata", "fail",
        f"video duration {actual:.3f}s differs from assembly duration "
        f"{float(expected):.3f}s (tolerance {tolerance:.2f}s)",
    )


def validate_export(inputs: ExportInputs, tools: FFmpegTools) -> ValidationResult:
    """Run every M6 validation check; failures are never hidden."""

    checks: list[Check] = []

    required = {
        "video": inputs.video,
        "SRT": inputs.srt,
        "VTT": inputs.vtt,
        "transcript": inputs.transcript,
        "assembly report": inputs.assembly_report,
        "EDL": inputs.edl,
    }
    for label, path in required.items():
        checks.append(
            Check(f"required {label} present", "pass" if path.is_file() else "fail", str(path))
        )
    checks.append(
        Check(
            "optional caption report",
            "pass" if inputs.caption_report else "warn",
            str(inputs.caption_report)
            if inputs.caption_report
            else "not found; reported as a warning",
        )
    )
    if any(check.status == "fail" for check in checks[: len(required)]):
        return ValidationResult(tuple(checks))

    try:
        info = probe_media(tools.ffprobe, inputs.video)
        checks.append(
            Check(
                "video readable",
                "pass",
                f"{info.width}x{info.height} {info.video_codec}, "
                f"{info.duration_seconds}s",
            )
        )
    except MediaProbeError as exc:
        checks.append(Check("video readable", "fail", str(exc)))
        info = None

    documents: dict[str, dict] = {}
    for label, path in (
        ("transcript", inputs.transcript),
        ("assembly report", inputs.assembly_report),
        ("EDL", inputs.edl),
    ):
        try:
            documents[label] = _read_json(path, label)
            checks.append(Check(f"{label} is valid JSON", "pass", path.name))
        except ExportError as exc:
            checks.append(Check(f"{label} is valid JSON", "fail", str(exc)))
    if inputs.caption_report:
        try:
            documents["caption report"] = _read_json(inputs.caption_report, "caption report")
            checks.append(Check("caption report is valid JSON", "pass", inputs.caption_report.name))
        except ExportError as exc:
            checks.append(Check("caption report is valid JSON", "fail", str(exc)))

    if info is not None and "assembly report" in documents:
        checks.append(_duration_check(info, documents["assembly report"]))

    srt_cues: list[tuple[float, float, str]] | None = None
    vtt_cues: list[tuple[float, float, str]] | None = None
    for label, path, parser, store in (
        ("SRT", inputs.srt, parse_srt, "srt"),
        ("VTT", inputs.vtt, parse_vtt, "vtt"),
    ):
        try:
            cues = parser(path.read_text(encoding="utf-8"))
            if store == "srt":
                srt_cues = cues
            else:
                vtt_cues = cues
            checks.append(Check(f"{label} is valid", "pass", f"{len(cues)} cue(s)"))
        except (OSError, ExportError) as exc:
            checks.append(Check(f"{label} is valid", "fail", str(exc)))

    if info is not None and info.duration_seconds:
        caption_sets: dict[str, list[tuple[float, float, str]] | None] = {
            "SRT": srt_cues,
            "VTT": vtt_cues,
        }
        for label, caption_cues in caption_sets.items():
            if not caption_cues:
                continue
            last_end = max(cue[1] for cue in caption_cues)
            limit = info.duration_seconds + CAPTION_END_TOLERANCE
            checks.append(
                Check(
                    f"{label} timestamps fit the final video",
                    "pass" if last_end <= limit else "fail",
                    f"last caption ends {last_end:.3f}s, video {info.duration_seconds:.3f}s",
                )
            )

    if srt_cues and vtt_cues and len(srt_cues) != len(vtt_cues):
        checks.append(
            Check("SRT and VTT agree", "warn", f"SRT {len(srt_cues)} vs VTT {len(vtt_cues)} cues")
        )
    elif srt_cues and vtt_cues:
        checks.append(Check("SRT and VTT agree", "pass", f"{len(srt_cues)} cues each"))

    return ValidationResult(tuple(checks))


def _validation_document(job_id: str, result: ValidationResult) -> dict[str, object]:
    return {
        "schema_version": 1,
        "job_id": job_id,
        "created_at": _now(),
        "status": result.status,
        "summary": {
            "checks": len(result.checks),
            "passed": sum(1 for check in result.checks if check.status == "pass"),
            "warnings": len(result.warnings),
            "failed": len(result.failed),
        },
        "checks": [
            {"name": check.name, "status": check.status, "detail": check.detail}
            for check in result.checks
        ],
    }


def create_export(
    inputs: ExportInputs,
    export_root: str | Path,
    *,
    overwrite: bool = False,
    tools: FFmpegTools,
) -> ExportOutcome:
    """Validate and build the export package, finalizing it atomically."""

    result = validate_export(inputs, tools)
    if result.failed:
        reasons = "; ".join(check.detail for check in result.failed)
        raise ExportError(f"Export validation failed: {reasons}")

    root = Path(export_root)
    package_dir = root / inputs.job_id
    if package_dir.exists() and not overwrite:
        raise ExportError(
            f"Export already exists: {package_dir} (use --overwrite to replace it)."
        )
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f".tmp-{inputs.job_id}-{os.getpid()}"
    if temporary.exists():
        shutil.rmtree(temporary)

    try:
        video_dir = temporary / "video"
        captions_dir = temporary / "captions"
        metadata_dir = temporary / "metadata"
        for directory in (video_dir, captions_dir, metadata_dir):
            directory.mkdir(parents=True)

        copied: list[tuple[Path, Path]] = [
            (inputs.video, video_dir / "final_video.mp4"),
            (inputs.srt, captions_dir / "subtitles.srt"),
            (inputs.vtt, captions_dir / "subtitles.vtt"),
            (inputs.transcript, metadata_dir / "transcript.json"),
            (inputs.assembly_report, metadata_dir / "assembly_report.json"),
            (inputs.edl, metadata_dir / "edl.json"),
        ]
        if inputs.caption_report:
            copied.append((inputs.caption_report, metadata_dir / "caption_report.json"))
        for source, destination in copied:
            shutil.copy2(source, destination)

        files = [
            {
                "path": destination.relative_to(temporary).as_posix(),
                "size_bytes": destination.stat().st_size,
                "sha256": _sha256(destination),
            }
            for _, destination in copied
        ]
        video_relative = "video/final_video.mp4"
        caption_paths = {
            "srt": "captions/subtitles.srt",
            "vtt": "captions/subtitles.vtt",
        }
        metadata_paths = {
            "transcript": "metadata/transcript.json",
            "assembly_report": "metadata/assembly_report.json",
            "edl": "metadata/edl.json",
            "caption_report": "metadata/caption_report.json"
            if inputs.caption_report
            else None,
        }
        package = {
            "video": video_relative,
            "captions": caption_paths,
            "metadata": metadata_paths,
        }
        manifest = {
            "schema_version": 1,
            "milestone": "M6",
            "job_id": inputs.job_id,
            "created_at": _now(),
            "source": {
                "m5_root": str(inputs.m5_root),
                "transcript": str(inputs.transcript),
                "assembly_report": str(inputs.assembly_report),
                "edl": str(inputs.edl),
                "caption_report": str(inputs.caption_report) if inputs.caption_report else None,
            },
            "package": package,
            "files": files,
            "validation": {
                "status": result.status,
                "report": "validation_report.json",
                "warnings": len(result.warnings),
                "failed": len(result.failed),
            },
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (temporary / "validation_report.json").write_text(
            json.dumps(
                _validation_document(inputs.job_id, result), ensure_ascii=False, indent=2
            )
            + "\n",
            encoding="utf-8",
        )

        # Every manifest path must resolve inside the finished package.
        for relative in (
            video_relative,
            *caption_paths.values(),
            *[value for value in metadata_paths.values() if value],
        ):
            if not (temporary / relative).is_file():
                raise ExportError(f"Manifest path does not resolve: {relative}")

        if package_dir.exists():
            shutil.rmtree(package_dir)  # only after the new package is complete
        temporary.rename(package_dir)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise

    return ExportOutcome(
        job_id=inputs.job_id,
        package_dir=package_dir,
        manifest_path=package_dir / "manifest.json",
        validation_path=package_dir / "validation_report.json",
        validation=result,
    )
