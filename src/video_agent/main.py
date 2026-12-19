"""Command line entry point for the AI Video Agent.

Usage examples (run from the project root with ``set PYTHONPATH=src``):

    python -m video_agent.main scan "C:\\Videos"
    python -m video_agent.main scan "C:\\Videos" --recursive
    python -m video_agent.main cut manifests\\<job>.json --select 0 0:10 0:25
    python -m video_agent.main cut manifests\\<job>.json --select 0 0:10 0:25 --dry-run
    python -m video_agent.main batch jobs\\batch.json --dry-run
    python -m video_agent.main assemble output\\m3\\<job>\\edl.json --dry-run
    python -m video_agent.main transcribe output\\m3\\<job>\\edl.json
    python -m video_agent.main caption output\\m5b\\transcripts\\<job>.json `
        --assembly-report output\\m4\\<job>\\assembly_report.json
    python -m video_agent.main export <m5b-job-id>
    python -m video_agent.main plan output\\m5b\\transcripts\\<job>.json
    python -m video_agent.main plan --review output\\m8\\plans\\<job>.plan.json
    python -m video_agent.main plan --approve D0001 D0002 --plan output\\m8\\plans\\<job>.plan.json
    python -m video_agent.main visual "C:\\Videos\\clip.mp4" --interval 1.0
    python -m video_agent.main visual --review output\\m9\\<job>\\visual_report.json
    python -m video_agent.main analyze "C:\\Videos\\clip.mp4" --transcript transcript.json
    python -m video_agent.main doctor
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow ``python src/video_agent/main.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from video_agent.assembler import (
    AssemblyFailed,
    assemble,
    build_prep,
    format_prep,
)
from video_agent.assembly import AssemblyError, format_plan, load_edl
from video_agent.batch import BatchJobError, format_batch_plan, load_batch_job
from video_agent.batch_runner import run_batch
from video_agent.captions import (
    CaptionError,
    build_caption_report,
    load_assembly_timings,
    load_transcript,
    map_transcript,
    refine_cues,
    render_srt,
    render_vtt,
    validate_cues,
)
from video_agent.contact_sheets import ContactSheetError, generate_contact_sheet
from video_agent.cutter import CutError, cut_segment, unique_path
from video_agent.edit_analysis import EditAnalysisError
from video_agent.edit_analysis import load_transcript as load_edit_transcript
from video_agent.edit_list import build_clip_edit_list, build_m2_manifest, write_json
from video_agent.edit_plan import (
    EditPlanError,
    build_plan,
    format_plan_summary,
    load_plan,
    set_approvals,
    write_plan,
)
from video_agent.edit_plan import format_review as format_plan_review
from video_agent.exporter import ExportError, create_export, resolve_export_inputs
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg
from video_agent.manifest import build_manifest, new_job_id, write_manifest
from video_agent.media_scanner import MediaProbeError, discover_media, probe_media
from video_agent.selection import (
    SelectionError,
    build_segment,
    format_preview,
    load_manifest,
    resolve_video,
)
from video_agent.transcription import (
    DEFAULT_MODEL,
    TranscriptionError,
    create_model,
    transcribe_plan,
)
from video_agent.visual_analysis import VisualAnalysisError, analyze_video
from video_agent.visual_integration import (
    VisualIntegrationError,
    build_combined_report,
    write_combined_report,
)
from video_agent.visual_report import (
    VisualReportError,
    build_report,
    format_review,
    load_report,
    write_report,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
DEFAULT_MANIFEST_DIR = PROJECT_ROOT / "manifests"


def _scan(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    try:
        files = discover_media(args.directory, recursive=args.recursive)
    except (FileNotFoundError, NotADirectoryError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir).expanduser() if args.output_dir else DEFAULT_OUTPUT_DIR
    manifest_dir = (
        Path(args.manifest_dir).expanduser() if args.manifest_dir else DEFAULT_MANIFEST_DIR
    )
    job_id = new_job_id()
    videos: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []

    print(f"Job {job_id}: {len(files)} media file(s) found in {args.directory}")
    for path in files:
        print(f"  scanning {path.name} ...", end=" ")
        try:
            info = probe_media(tools.ffprobe, path)
        except MediaProbeError as exc:
            failures.append({"source_path": str(path), "error": str(exc)})
            print(f"FAILED ({exc})")
            continue

        record = info.to_dict()
        sheet_path = output_dir / f"{path.stem}.jpg"
        try:
            sheet = generate_contact_sheet(
                tools.ffmpeg,
                path,
                sheet_path,
                info.duration_seconds,
                max_frames=args.max_frames,
            )
            record["contact_sheet"] = str(sheet)
            print(f"OK (sheet: {sheet.name})")
        except ContactSheetError as exc:
            record["contact_sheet"] = None
            record["contact_sheet_error"] = str(exc)
            print(f"OK (no sheet: {exc})")
        videos.append(record)

    manifest = build_manifest(
        job_id=job_id,
        input_directory=str(Path(args.directory).expanduser().resolve()),
        recursive=args.recursive,
        ffmpeg_info={"path": str(tools.ffmpeg), "version": tools.ffmpeg_version},
        ffprobe_info={"path": str(tools.ffprobe), "version": tools.ffprobe_version},
        discovered_files=len(files),
        videos=videos,
        failures=failures,
    )
    manifest_path = write_manifest(manifest, manifest_dir / f"{job_id}.json")
    print(
        f"Done: {len(videos)} scanned, {len(failures)} failed. "
        f"Manifest: {manifest_path}"
    )
    return 0 if not failures else 1


def _cut(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    try:
        videos = load_manifest(args.manifest)
        segments = []
        for selector, start, end in args.select:
            video = resolve_video(videos, selector)
            segments.append(build_segment(video, start, end))
    except SelectionError as exc:
        print(f"Selection error: {exc}", file=sys.stderr)
        return 2

    print(format_preview(segments))
    if args.dry_run:
        print("Dry run: nothing was cut.")
        return 0

    job_id = new_job_id()
    root = Path(args.output_dir).expanduser() if args.output_dir else DEFAULT_OUTPUT_DIR / "m2"
    job_dir = root / job_id
    clips_dir = job_dir / "clips"
    edits_dir = job_dir / "edit_lists"

    selections: list[dict[str, object]] = []
    clips: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []

    for index, segment in enumerate(segments):
        selections.append(
            {
                "segment_index": index,
                "video_index": segment.video.index,
                "source_path": segment.video.source_path,
                "start_seconds": segment.start,
                "end_seconds": segment.end,
                "duration_seconds": segment.duration,
            }
        )
        print(f"  cutting [{index}] ...", end=" ")
        try:
            result = cut_segment(
                tools,
                segment,
                clips_dir,
                requested_mode=args.mode,
                codec=args.codec,
                segment_index=index,
            )
        except CutError as exc:
            failures.append(
                {
                    "segment_index": index,
                    "source_path": segment.video.source_path,
                    "start_seconds": segment.start,
                    "end_seconds": segment.end,
                    "error": str(exc),
                }
            )
            print(f"FAILED ({exc})")
            continue

        edit_list = build_clip_edit_list(
            segment, result, job_id=job_id, source_manifest=args.manifest
        )
        edit_path = write_json(
            edit_list, edits_dir / f"{result.output_path.stem}.edit.json"
        )
        record = dict(edit_list)
        record["edit_list_path"] = str(edit_path)
        clips.append(record)
        print(f"OK -> {result.output_path.name} ({result.mode})")

    manifest = build_m2_manifest(
        job_id=job_id,
        source_manifest=args.manifest,
        ffmpeg_info={"path": str(tools.ffmpeg), "version": tools.ffmpeg_version},
        ffprobe_info={"path": str(tools.ffprobe), "version": tools.ffprobe_version},
        selections=selections,
        clips=clips,
        failures=failures,
    )
    manifest_path = write_json(manifest, job_dir / "manifest.json")
    print(
        f"Done: {len(clips)} clip(s) created, {len(failures)} failed. "
        f"Job directory: {job_dir} (manifest: {manifest_path.name})"
    )
    return 0 if not failures else 1


def _batch(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    try:
        job = load_batch_job(args.job_file)
    except BatchJobError as exc:
        print(f"Batch job error: {exc}", file=sys.stderr)
        return 2

    print(format_batch_plan(job))
    if args.dry_run:
        print("Dry run: nothing was cut.")
        return 0

    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else (job.output_dir or DEFAULT_OUTPUT_DIR / "m3")
    )
    outcome = run_batch(job, tools, root)
    print(
        f"Batch {outcome.job_id}: {outcome.succeeded} clip(s) created, "
        f"{outcome.failed} failed. EDL: {outcome.edl_path}"
    )
    return 0 if outcome.failed == 0 else 1


def _assemble(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    try:
        plan = load_edl(args.edl_path, strict=args.strict)
    except AssemblyError as exc:
        print(f"Assembly error: {exc}", file=sys.stderr)
        return 2

    print(format_plan(plan))
    try:
        prep = build_prep(
            plan,
            tools,
            resolution=args.resolution,
            fps=args.fps,
            video_bitrate=args.video_bitrate,
        )
    except AssemblyFailed as exc:
        print(f"Assembly error: {exc}", file=sys.stderr)
        return 2
    print(format_prep(prep))

    if args.dry_run:
        print("Dry run: nothing was assembled.")
        return 0

    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "m4"
    )
    try:
        outcome = assemble(prep, tools, root)
    except AssemblyFailed as exc:
        print(f"Assembly failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Assembled {outcome.assembled} clip(s) "
        f"({outcome.skipped} skipped) into {outcome.final_path} "
        f"({outcome.duration_seconds}s). Report: {outcome.report_path}"
    )
    return 0


def _transcribe(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    try:
        plan = load_edl(args.edl_path)
    except AssemblyError as exc:
        print(f"Transcription error: {exc}", file=sys.stderr)
        return 2

    try:
        model = create_model(
            args.model, model_dir=args.model_dir, threads=args.threads
        )
    except TranscriptionError as exc:
        print(f"Transcription error: {exc}", file=sys.stderr)
        return 2

    print(f"Transcribing {len(plan.clips)} clip(s) with {args.model} (CPU, int8) ...")

    def progress(record) -> None:
        detail = f" ({record.error})" if record.error else ""
        print(f"  {record.clip_id}: {record.status}{detail}")

    document = transcribe_plan(
        plan,
        tools,
        model,
        model_name=args.model,
        vad=not args.no_vad,
        progress=progress,
    )
    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "m5b"
    )
    target = unique_path(root / "transcripts" / f"{document.job_id}.json")
    write_json(document.to_dict(), target)
    summary = document.summary()
    print(
        f"Done: {summary['succeeded']} transcribed, {summary['skipped']} skipped, "
        f"{summary['failed']} failed. Transcript: {target}"
    )
    return 0 if summary["failed"] == 0 else 1


def _caption(args: argparse.Namespace) -> int:
    try:
        transcript = load_transcript(args.transcript)
        timings, final_duration = load_assembly_timings(args.assembly_report)
    except CaptionError as exc:
        print(f"Caption error: {exc}", file=sys.stderr)
        return 2

    mapped, dropped = map_transcript(transcript, timings, final_duration=final_duration)
    cues, adjustments = refine_cues(mapped, final_duration=final_duration)
    warnings = validate_cues(cues, final_duration)
    for warning in warnings:
        print(f"  warning: {warning}", file=sys.stderr)

    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "m5b"
    )
    job_id = str(transcript.get("job_id") or new_job_id())
    srt_path = vtt_path = None
    if cues:
        captions_dir = root / "captions"
        captions_dir.mkdir(parents=True, exist_ok=True)
        if args.format in ("srt", "both"):
            srt_path = unique_path(captions_dir / f"{job_id}.srt")
            srt_path.write_text(render_srt(cues), encoding="utf-8")
        if args.format in ("vtt", "both"):
            vtt_path = unique_path(captions_dir / f"{job_id}.vtt")
            vtt_path.write_text(render_vtt(cues), encoding="utf-8")

    report = build_caption_report(
        transcript_path=args.transcript,
        assembly_report_path=args.assembly_report,
        cues=cues,
        dropped=dropped,
        warnings=warnings,
        final_duration=final_duration,
        srt_path=srt_path,
        vtt_path=vtt_path,
        adjustments=adjustments,
    )
    report_path = unique_path(root / "reports" / f"{job_id}.caption.json")
    write_json(report, report_path)
    if not cues:
        print(
            f"No caption cues could be mapped ({len(dropped)} dropped). "
            f"Report: {report_path}",
            file=sys.stderr,
        )
        return 1
    print(
        f"Captions: {len(cues)} cues, {len(dropped)} dropped, "
        f"{len(warnings)} warning(s). SRT: {srt_path} VTT: {vtt_path} "
        f"Report: {report_path}"
    )
    return 0


def _export(args: argparse.Namespace) -> int:
    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return 2

    m5_root = (
        Path(args.m5_dir).expanduser() if args.m5_dir else DEFAULT_OUTPUT_DIR / "m5b"
    )
    export_root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "exports"
    )
    try:
        inputs = resolve_export_inputs(
            args.job_id, m5_root=m5_root, assembly_report=args.assembly_report
        )
        outcome = create_export(
            inputs, export_root, overwrite=args.overwrite, tools=tools
        )
    except ExportError as exc:
        print(f"Export error: {exc}", file=sys.stderr)
        return 2

    for check in outcome.validation.checks:
        if check.status != "pass":
            print(f"  {check.status}: {check.name} - {check.detail}", file=sys.stderr)
    print(
        f"Export {outcome.job_id}: {outcome.validation.status} "
        f"({len(outcome.validation.checks)} checks, "
        f"{len(outcome.validation.warnings)} warning(s))"
    )
    print(f"Package:    {outcome.package_dir}")
    print(f"Manifest:   {outcome.manifest_path}")
    print(f"Validation: {outcome.validation_path}")
    return 0


def _plan(args: argparse.Namespace) -> int:
    if args.review:
        if args.transcript or args.approve or args.reject:
            print("Use --review on its own.", file=sys.stderr)
            return 2
        try:
            document = load_plan(args.review)
        except EditPlanError as exc:
            print(f"Plan error: {exc}", file=sys.stderr)
            return 2
        print(format_plan_review(document))
        return 0

    if args.approve or args.reject:
        if args.approve and args.reject:
            print("Use either --approve or --reject, not both.", file=sys.stderr)
            return 2
        if not args.plan_file:
            print("--approve/--reject require --plan <plan.json>.", file=sys.stderr)
            return 2
        state = "approved" if args.approve else "rejected"
        identifiers = args.approve or args.reject
        try:
            result = set_approvals(args.plan_file, identifiers, state)
        except EditPlanError as exc:
            print(f"Plan error: {exc}", file=sys.stderr)
            return 2
        print(
            f"{state}: {', '.join(result['changed'])} in {result['plan']} "
            f"| counts={result['counts']} validation={result['validation']}"
        )
        return 0

    if not args.transcript:
        print(
            "Provide a transcript to plan, or use --review/--approve/--reject.",
            file=sys.stderr,
        )
        return 2
    try:
        document = build_plan(args.transcript, gap_threshold=args.gap_threshold)
    except EditPlanError as exc:
        print(f"Plan error: {exc}", file=sys.stderr)
        return 2
    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "m8"
    )
    target = write_plan(document, root / "plans" / f"{document['job_id']}.plan.json")
    print(format_plan_summary(document))
    print(f"Plan written: {target}")
    return 0


def _visual_options(args: argparse.Namespace) -> dict:
    return {
        "interval": args.interval,
        "max_frames": args.max_frames,
        "thumb_width": args.resolution,
        "scene_threshold": args.scene_threshold,
        "min_scene": args.min_scene,
        "black_threshold": args.black_threshold,
        "freeze_min": args.freeze_min_duration,
        "max_representatives": args.max_representatives,
    }


def _prepare_visual_job(args: argparse.Namespace):
    """Run the visual analysis into a fresh job directory (shared by CLI modes)."""

    try:
        tools = discover_ffmpeg(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe)
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg discovery failed: {exc}", file=sys.stderr)
        return None
    root = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else DEFAULT_OUTPUT_DIR / "m9"
    )
    job_id = new_job_id()
    job_dir = unique_path(root / job_id)
    job_dir.mkdir(parents=True)
    try:
        analysis = analyze_video(tools, args.video, job_dir, **_visual_options(args))
    except VisualAnalysisError as exc:
        print(f"Visual analysis failed: {exc}", file=sys.stderr)
        return None
    document = build_report(job_id, analysis)
    report_path = write_report(document, job_dir / "visual_report.json")
    return tools, document, report_path, job_dir


def _print_visual_summary(document: dict, report_path: Path) -> None:
    media = document["media"]
    print(
        f"Visual analysis {document['job_id']}: {media['width']}x{media['height']} "
        f"{media['duration_seconds']}s {media['video_codec']}"
    )
    print(
        f"  samples={document['sampling']['sampled']} "
        f"scenes={len(document['scenes'])} "
        f"black={len(document['black_frames'])} "
        f"freezes={len(document['freeze_candidates'])} "
        f"representatives={len(document['representative_frames'])} "
        f"continuity={len(document['continuity'])}"
    )
    print(
        "  processing: "
        + ", ".join(f"{key}={value}s" for key, value in document["processing"].items())
    )
    for warning in document.get("warnings") or []:
        print(f"  warning: {warning}", file=sys.stderr)
    print(f"  report: {report_path}")


def _visual(args: argparse.Namespace) -> int:
    if args.review:
        if args.video:
            print("Use --review on its own.", file=sys.stderr)
            return 2
        try:
            document = load_report(args.review)
        except VisualReportError as exc:
            print(f"Visual report error: {exc}", file=sys.stderr)
            return 2
        print(format_review(document))
        return 0
    if not args.video:
        print("Give me a video to analyse, or --review a report.", file=sys.stderr)
        return 2
    prepared = _prepare_visual_job(args)
    if prepared is None:
        return 2
    _tools, document, report_path, _job_dir = prepared
    _print_visual_summary(document, report_path)
    return 0


def _analyze(args: argparse.Namespace) -> int:
    prepared = _prepare_visual_job(args)
    if prepared is None:
        return 2
    _tools, document, report_path, job_dir = prepared
    _print_visual_summary(document, report_path)
    try:
        transcript = load_edit_transcript(args.transcript)
    except EditAnalysisError as exc:
        print(f"Transcript error: {exc}", file=sys.stderr)
        return 2
    try:
        combined = build_combined_report(
            document,
            transcript,
            visual_report_path=report_path,
            assembly_report=args.assembly_report,
        )
    except VisualIntegrationError as exc:
        print(f"Integration error: {exc}", file=sys.stderr)
        return 2
    combined_path = write_combined_report(combined, job_dir / "combined_report.json")
    print(f"Combined analysis: {combined['summary']}")
    alignment = combined.get("alignment")
    warnings = alignment.get("warnings") if isinstance(alignment, dict) else None
    for warning in warnings or []:
        print(f"  warning: {warning}", file=sys.stderr)
    print(f"  combined report: {combined_path}")
    return 0


def _doctor(_args: argparse.Namespace) -> int:
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")

    try:
        tools = discover_ffmpeg()
        print(f"FFmpeg: OK  {tools.ffmpeg}")
        print(f"        {tools.ffmpeg_version}")
        print(f"FFprobe: OK  {tools.ffprobe}")
        print(f"        {tools.ffprobe_version}")
    except FFmpegNotFoundError as exc:
        print(f"FFmpeg/FFprobe: NOT AVAILABLE - {exc}")

    for package in ("PIL", "numpy"):
        try:
            module = __import__(package)
            version = getattr(module, "__version__", "unknown")
            print(f"{package}: OK {version}")
        except ImportError:
            print(f"{package}: MISSING")

    output_dir = DEFAULT_OUTPUT_DIR
    if output_dir.exists():
        writable = output_dir.is_dir() and _is_writable(output_dir)
        print(f"Output directory: {output_dir} - exists, writable={writable}")
    else:
        print(f"Output directory: {output_dir} - does not exist (created on first scan)")
    return 0


def _is_writable(directory: Path) -> bool:
    probe = directory / ".write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="video-agent",
        description="Scan video folders and build contact sheets + manifests, then cut clips.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="Scan a directory of videos.")
    scan.add_argument("directory", help="Directory containing video files.")
    scan.add_argument("--recursive", action="store_true", help="Scan subdirectories.")
    scan.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    scan.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    scan.add_argument("--output-dir", default=None, help="Contact sheet directory.")
    scan.add_argument("--manifest-dir", default=None, help="Manifest directory.")
    scan.add_argument(
        "--max-frames",
        type=int,
        default=12,
        choices=range(1, 13),
        metavar="1-12",
        help="Maximum frames per contact sheet (default 12).",
    )
    scan.set_defaults(handler=_scan)

    cut = subparsers.add_parser("cut", help="Cut timestamped clips from an M1 manifest.")
    cut.add_argument("manifest", help="Path to an M1 manifest JSON.")
    cut.add_argument(
        "--select",
        nargs=3,
        action="append",
        required=True,
        metavar=("VIDEO", "START", "END"),
        help=(
            "Video index/filename/source path plus start and end timestamps "
            "(SS, MM:SS or HH:MM:SS[.mmm]). Repeatable."
        ),
    )
    cut.add_argument(
        "--mode",
        choices=("auto", "copy", "reencode"),
        default="auto",
        help="Cut strategy: auto prefers stream copy only when keyframe-aligned.",
    )
    cut.add_argument(
        "--codec",
        default="h264_mf",
        help="Video codec used for re-encoded cuts (default h264_mf).",
    )
    cut.add_argument("--output-dir", default=None, help="M2 output root directory.")
    cut.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the edit decisions without cutting anything.",
    )
    cut.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    cut.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    cut.set_defaults(handler=_cut)

    batch = subparsers.add_parser("batch", help="Run a validated batch job descriptor.")
    batch.add_argument("job_file", help="Path to the batch JSON descriptor.")
    batch.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the whole job and show the plan without cutting.",
    )
    batch.add_argument("--output-dir", default=None, help="M3 output root directory.")
    batch.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    batch.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    batch.set_defaults(handler=_batch)

    assemble_parser = subparsers.add_parser(
        "assemble", help="Assemble an M3 EDL into one review video."
    )
    assemble_parser.add_argument("edl_path", help="Path to an M3 combined EDL JSON.")
    assemble_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate, probe and show the plan without creating anything.",
    )
    assemble_parser.add_argument("--output-dir", default=None, help="M4 output root directory.")
    assemble_parser.add_argument(
        "--resolution", default=None, help="Target canvas WxH (even numbers)."
    )
    assemble_parser.add_argument(
        "--fps", type=float, default=None, help="Target frame rate."
    )
    assemble_parser.add_argument(
        "--video-bitrate", default="4M", help="Video bitrate for normalization (default 4M)."
    )
    assemble_parser.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    assemble_parser.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    assemble_parser.add_argument(
        "--strict",
        action="store_true",
        help="Abort if the EDL contains any failed M3 clip.",
    )
    assemble_parser.set_defaults(handler=_assemble)

    transcribe = subparsers.add_parser(
        "transcribe", help="Transcribe an M3 EDL's clips locally (faster-whisper)."
    )
    transcribe.add_argument("edl_path", help="Path to an M3 combined EDL JSON.")
    transcribe.add_argument(
        "--model", default=DEFAULT_MODEL, help="Whisper model name (default tiny.en)."
    )
    transcribe.add_argument(
        "--model-dir", default=None, help="Local model cache directory."
    )
    transcribe.add_argument(
        "--threads", type=int, default=2, help="CPU inference threads (default 2)."
    )
    transcribe.add_argument(
        "--no-vad",
        action="store_true",
        help="Disable speech activity detection (VAD is on by default).",
    )
    transcribe.add_argument("--output-dir", default=None, help="M5b output root.")
    transcribe.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    transcribe.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    transcribe.set_defaults(handler=_transcribe)

    caption = subparsers.add_parser(
        "caption", help="Map a transcript onto the assembled timeline; write SRT/VTT."
    )
    caption.add_argument("transcript", help="Transcript JSON from the transcribe command.")
    caption.add_argument(
        "--assembly-report", required=True, help="M4 assembly_report.json path."
    )
    caption.add_argument(
        "--format", choices=("srt", "vtt", "both"), default="both", help="Subtitle format."
    )
    caption.add_argument("--output-dir", default=None, help="M5b output root.")
    caption.set_defaults(handler=_caption)

    export = subparsers.add_parser(
        "export", help="Package a completed M5b job into a validated editor handoff."
    )
    export.add_argument("job_id", help="M5b transcript/caption job ID.")
    export.add_argument(
        "--assembly-report",
        default=None,
        help="Explicit M4 assembly report when the caption report is missing.",
    )
    export.add_argument(
        "--m5-dir", default=None, help="M5b output root (default output/m5b)."
    )
    export.add_argument(
        "--output-dir", default=None, help="Export root (default output/exports)."
    )
    export.add_argument(
        "--overwrite", action="store_true", help="Replace an existing export of this job."
    )
    export.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
    export.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")
    export.set_defaults(handler=_export)

    plan = subparsers.add_parser(
        "plan", help="Create, review or approve transcript-driven edit plans."
    )
    plan.add_argument(
        "transcript", nargs="?", default=None, help="M5 transcript JSON to plan from."
    )
    plan.add_argument(
        "--review", metavar="PLAN", default=None, help="Show a plan's decisions."
    )
    plan.add_argument(
        "--approve", nargs="+", metavar="ID", default=None, help="Approve decision IDs."
    )
    plan.add_argument(
        "--reject", nargs="+", metavar="ID", default=None, help="Reject decision IDs."
    )
    plan.add_argument(
        "--plan", dest="plan_file", default=None, help="Plan file for --approve/--reject."
    )
    plan.add_argument("--output-dir", default=None, help="M8 output root.")
    plan.add_argument(
        "--gap-threshold",
        type=float,
        default=2.0,
        help="Seconds between segments that count as a long pause (default 2).",
    )
    plan.set_defaults(handler=_plan)

    def add_visual_options(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--interval", type=float, default=1.0, help="Seconds between sampled frames."
        )
        command.add_argument(
            "--max-frames", type=int, default=120, help="Maximum sampled frames."
        )
        command.add_argument(
            "--resolution", type=int, default=320, help="Sampled frame width in pixels."
        )
        command.add_argument(
            "--scene-threshold", type=float, default=0.35, help="Scene change threshold (0-1)."
        )
        command.add_argument(
            "--min-scene", type=float, default=1.0, help="Minimum scene duration in seconds."
        )
        command.add_argument(
            "--black-threshold", type=float, default=24.0, help="Mean luma counted as near-black."
        )
        command.add_argument(
            "--freeze-min-duration", type=float, default=2.0,
            help="Seconds of identical frames before a freeze candidate.",
        )
        command.add_argument(
            "--max-representatives", type=int, default=2,
            help="Representative frames per scene (max 4).",
        )
        command.add_argument("--output-dir", default=None, help="M9 output root.")
        command.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg.exe path.")
        command.add_argument("--ffprobe", default=None, help="Explicit ffprobe.exe path.")

    visual = subparsers.add_parser(
        "visual", help="Analyze a video's visual structure (scenes, black frames, freezes)."
    )
    visual.add_argument("video", nargs="?", default=None, help="Video file to analyse.")
    visual.add_argument(
        "--review", metavar="REPORT", default=None, help="Review an existing report."
    )
    add_visual_options(visual)
    visual.set_defaults(handler=_visual)

    analyze = subparsers.add_parser(
        "analyze", help="Combine visual analysis with a transcript (M8 boundary)."
    )
    analyze.add_argument("video", help="Video file to analyse.")
    analyze.add_argument(
        "--transcript", required=True, help="M5 transcript JSON to align with the video."
    )
    analyze.add_argument(
        "--assembly-report", default=None,
        help="M4 assembly report for exact transcript alignment.",
    )
    add_visual_options(analyze)
    analyze.set_defaults(handler=_analyze)

    doctor = subparsers.add_parser("doctor", help="Report environment readiness.")
    doctor.set_defaults(handler=_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
