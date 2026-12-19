"""Tests for edit lists, the M2 manifest and the end-to-end cut CLI."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.cutter import CutResult  # noqa: E402
from video_agent.edit_list import (  # noqa: E402
    build_clip_edit_list,
    build_m2_manifest,
    write_json,
)
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.main import main as cli_main  # noqa: E402
from video_agent.manifest import build_manifest, write_manifest  # noqa: E402
from video_agent.media_scanner import probe_media  # noqa: E402
from video_agent.selection import ManifestVideo, Segment  # noqa: E402


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _canonical(path: object) -> str:
    """Filesystem-aware identity: long name, real case, normalized separators.

    Windows may hand out 8.3 short paths (RUNNER~1) or different case for the
    same location, so raw string comparison is not a path comparison.
    """

    return os.path.normcase(os.path.realpath(str(path)))


def _short_path(path: Path) -> str:
    """The 8.3 short form on Windows (the long form if 8.3 is disabled)."""

    if os.name != "nt":
        return str(path)
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    written = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)
    return buffer.value if written else str(path)


def _make_video(ffmpeg: Path, destination: Path, duration: int = 4) -> None:
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(destination),
    ]
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


class EditListUnitTests(unittest.TestCase):
    def _segment(self) -> Segment:
        video = ManifestVideo(
            index=2, source_path="C:/v/é.mp4", filename="é.mp4",
            duration=30.0, width=320, height=240, contact_sheet=None,
        )
        return Segment(video=video, start=5.0, end=12.5)

    def _result(self) -> CutResult:
        return CutResult(
            segment_index=0, output_path=Path("C:/out/clip.mp4"), mode="reencode",
            video_codec="h264", duration_seconds=7.5, size_bytes=1234,
        )

    def test_edit_list_fields(self) -> None:
        document = build_clip_edit_list(
            self._segment(), self._result(), job_id="job-1", source_manifest="m.json"
        )
        self.assertEqual(document["video_index"], 2)
        self.assertEqual(document["start_seconds"], 5.0)
        self.assertEqual(document["end_seconds"], 12.5)
        self.assertEqual(document["duration_seconds"], 7.5)
        self.assertEqual(document["mode"], "reencode")
        self.assertEqual(document["output_path"], str(Path("C:/out/clip.mp4")))
        self.assertIn("created_at", document)

    def test_m2_manifest_summary_and_failures(self) -> None:
        manifest = build_m2_manifest(
            job_id="job-2",
            source_manifest="m.json",
            ffmpeg_info={"path": "ff.exe", "version": "ffmpeg version test"},
            ffprobe_info={"path": "fp.exe", "version": "ffprobe version test"},
            selections=[{"segment_index": 0}, {"segment_index": 1}],
            clips=[{"output_path": "a.mp4"}],
            failures=[{"segment_index": 1, "error": "boom"}],
        )
        self.assertEqual(manifest["milestone"], "M2")
        self.assertEqual(manifest["summary"]["requested_segments"], 2)
        self.assertEqual(manifest["summary"]["clips_created"], 1)
        self.assertEqual(manifest["summary"]["failed_segments"], 1)
        self.assertEqual(manifest["failures"][0]["error"], "boom")

    def test_write_json_is_utf8_and_not_escaped(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_json({"name": "vidéo"}, Path(temporary) / "x" / "doc.json")
            text = path.read_text(encoding="utf-8")
            self.assertIn("vidéo", text)
            self.assertEqual(json.loads(text)["name"], "vidéo")


class CutCliIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.source = cls.root / "clip.mp4"
        _make_video(cls.tools.ffmpeg, cls.source)
        info = probe_media(cls.tools.ffprobe, cls.source)
        cls.manifest_path = write_manifest(
            build_manifest(
                job_id="m1-test",
                input_directory=str(cls.root),
                recursive=False,
                ffmpeg_info={"path": str(cls.tools.ffmpeg), "version": cls.tools.ffmpeg_version},
                ffprobe_info={"path": str(cls.tools.ffprobe), "version": cls.tools.ffprobe_version},
                discovered_files=1,
                videos=[info.to_dict()],
                failures=[],
            ),
            cls.root / "manifests" / "m1.json",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def test_dry_run_creates_nothing(self) -> None:
        output = self.root / "dry"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main([
                "cut", str(self.manifest_path), "--select", "0", "1", "2",
                "--dry-run", "--output-dir", str(output),
            ])
        self.assertEqual(code, 0)
        self.assertIn("Edit decisions", buffer.getvalue())
        self.assertFalse(output.exists())

    def test_cut_creates_clip_edit_list_and_manifest(self) -> None:
        output = self.root / "job"
        manifest_before = _sha256(self.manifest_path)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main([
                "cut", str(self.manifest_path),
                "--select", "0", "0.5", "2.0",
                "--select", "0", "2.5", "3.5",
                "--mode", "reencode", "--codec", "mpeg4",
                "--output-dir", str(output),
            ])
        self.assertEqual(code, 0, buffer.getvalue())
        job_dirs = list(output.glob("*"))
        self.assertEqual(len(job_dirs), 1)
        job = job_dirs[0]
        clips = list((job / "clips").glob("*.mp4"))
        edits = list((job / "edit_lists").glob("*.edit.json"))
        self.assertEqual(len(clips), 2)
        self.assertEqual(len(edits), 2)
        manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["summary"]["clips_created"], 2)
        self.assertEqual(manifest["summary"]["failed_segments"], 0)
        # Compare filesystem identity, not raw strings: Windows may represent
        # the same location as an 8.3 short path on CI and a long path here.
        self.assertEqual(
            _canonical(manifest["clips"][0]["source_path"]), _canonical(self.source)
        )
        self.assertEqual(_sha256(self.manifest_path), manifest_before)

    def test_equivalent_windows_path_representations(self) -> None:
        source = self.source
        self.assertEqual(_canonical(str(source).replace("\\", "/")), _canonical(source))
        if os.name == "nt":
            upper_drive = str(source)[0].upper() + str(source)[1:]
            self.assertEqual(_canonical(upper_drive), _canonical(source))
            short = Path(_short_path(source.parent)) / source.name
            self.assertEqual(_canonical(short), _canonical(source))

    def test_invalid_selection_is_rejected(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = cli_main([
                "cut", str(self.manifest_path), "--select", "0", "5", "1",
                "--output-dir", str(self.root / "bad"),
            ])
        self.assertEqual(code, 2)
        self.assertIn("Selection error", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
