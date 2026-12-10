"""Command line entry point for the AI Video Agent.

Usage examples (run from the project root with ``set PYTHONPATH=src``):

    python -m video_agent.main scan "C:\\Videos"
    python -m video_agent.main scan "C:\\Videos" --recursive
    python -m video_agent.main doctor
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow ``python src/video_agent/main.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from video_agent.contact_sheets import ContactSheetError, generate_contact_sheet
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg
from video_agent.manifest import build_manifest, new_job_id, write_manifest
from video_agent.media_scanner import MediaProbeError, discover_media, probe_media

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
        description="Scan video folders and build contact sheets + manifests.",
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

    doctor = subparsers.add_parser("doctor", help="Report environment readiness.")
    doctor.set_defaults(handler=_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
