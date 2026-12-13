"""Tests for export packaging and validation."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.exporter import (  # noqa: E402
    ExportError,
    create_export,
    parse_srt,
    parse_vtt,
    resolve_export_inputs,
    validate_export,
)
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.main import main as cli_main  # noqa: E402

SRT_TEXT = (
    "1\n00:00:00,500 --> 00:00:01,500\nHello world\n\n"
    "2\n00:00:02,000 --> 00:00:03,500\nSecond cue\n"
)
VTT_TEXT = (
    "WEBVTT\n\n00:00:00.500 --> 00:00:01.500\nHello world\n\n"
    "00:00:02.000 --> 00:00:03.500\nSecond cue\n"
)


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _make_video(ffmpeg: Path, destination: Path, duration: int = 4) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(destination),
    ]
    subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)


class SubtitleParserTests(unittest.TestCase):
    def test_valid_srt(self) -> None:
        cues = parse_srt(SRT_TEXT)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0], (0.5, 1.5, "Hello world"))

    def test_invalid_srt_rejected(self) -> None:
        for bad in ("", "1\nnot a timing line\nhello\n", "1\n00:00:01,000 --> 00:00:01,000\nx\n"):
            with self.subTest(value=bad[:20]), self.assertRaises(ExportError):
                parse_srt(bad)

    def test_valid_vtt(self) -> None:
        cues = parse_vtt(VTT_TEXT)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[1], (2.0, 3.5, "Second cue"))

    def test_invalid_vtt_rejected(self) -> None:
        for bad in ("no header", "WEBVTT\n\ninvalid\n", "WEBVTT\n\n00:00:02.000 --> 00:00:01.000\nx\n"):
            with self.subTest(value=bad[:20]), self.assertRaises(ExportError):
                parse_vtt(bad)

    def test_vtt_with_metadata_and_cue_ids(self) -> None:
        text = "WEBVTT\nKind: captions\n\nNOTE a comment\n\ncue-1\n00:01.000 --> 00:02.000\nHi\n"
        cues = parse_vtt(text)
        self.assertEqual(cues, [(1.0, 2.0, "Hi")])


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.video_source = cls.root / "fixture.mp4"
        _make_video(cls.tools.ffmpeg, cls.video_source)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def setUp(self) -> None:
        self.case = Path(tempfile.mkdtemp(prefix="export_case_", dir=self.root))
        self.job_id = "job-export-1"
        self.m5 = self.case / "m5b"
        for name in ("transcripts", "captions", "reports"):
            (self.m5 / name).mkdir(parents=True)
        self.video = self.case / "review.mp4"
        shutil.copy2(self.video_source, self.video)
        self.edl = self.case / "edl.json"
        self.edl.write_text(json.dumps({"milestone": "M3", "clips": []}), encoding="utf-8")
        self.assembly = self.case / "assembly_report.json"
        self._write_assembly(4.0)
        self.transcript = self.m5 / "transcripts" / f"{self.job_id}.json"
        self.transcript.write_text(
            json.dumps({"job_id": self.job_id, "source_edl": str(self.edl), "clips": []}),
            encoding="utf-8",
        )
        self.caption_report = self.m5 / "reports" / f"{self.job_id}.caption.json"
        self.caption_report.write_text(
            json.dumps({"job_id": self.job_id, "assembly_report": str(self.assembly)}),
            encoding="utf-8",
        )
        self.srt = self.m5 / "captions" / f"{self.job_id}.srt"
        self.vtt = self.m5 / "captions" / f"{self.job_id}.vtt"
        self.srt.write_text(SRT_TEXT, encoding="utf-8")
        self.vtt.write_text(VTT_TEXT, encoding="utf-8")
        self.export_root = self.case / "exports"

    def _write_assembly(self, duration: float) -> None:
        self.assembly.write_text(
            json.dumps(
                {
                    "milestone": "M4",
                    "clips": [
                        {"position": 0, "clip_index": 0, "normalized_duration_seconds": duration}
                    ],
                    "final_output": {"path": str(self.video), "duration_seconds": duration},
                }
            ),
            encoding="utf-8",
        )

    def _inputs(self, **kwargs):
        return resolve_export_inputs(self.job_id, m5_root=self.m5, **kwargs)

    def test_resolves_all_inputs(self) -> None:
        inputs = self._inputs()
        self.assertEqual(inputs.video, self.video)
        self.assertEqual(inputs.srt, self.srt)
        self.assertEqual(inputs.edl, self.edl)
        self.assertEqual(inputs.caption_report, self.caption_report)

    def test_complete_export(self) -> None:
        video_hash = _sha256(self.video)
        edl_hash = _sha256(self.edl)
        outcome = create_export(self._inputs(), self.export_root, tools=self.tools)

        package = outcome.package_dir
        for relative in (
            "video/final_video.mp4",
            "captions/subtitles.srt",
            "captions/subtitles.vtt",
            "metadata/transcript.json",
            "metadata/assembly_report.json",
            "metadata/edl.json",
            "metadata/caption_report.json",
            "manifest.json",
            "validation_report.json",
        ):
            self.assertTrue((package / relative).is_file(), relative)

        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        for value in (
            manifest["package"]["video"],
            manifest["package"]["captions"]["srt"],
            manifest["package"]["captions"]["vtt"],
            *[v for v in manifest["package"]["metadata"].values() if v],
        ):
            self.assertTrue((package / value).is_file(), value)
        for entry in manifest["files"]:
            self.assertEqual(len(entry["sha256"]), 64)

        report = json.loads((package / "validation_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(_sha256(self.video), video_hash)
        self.assertEqual(_sha256(self.edl), edl_hash)

    def test_missing_video_fails(self) -> None:
        self.video.unlink()
        with self.assertRaises(ExportError):
            self._inputs()

    def test_missing_captions_fail(self) -> None:
        self.srt.unlink()
        with self.assertRaises(ExportError):
            self._inputs()

    def test_missing_caption_report_requires_explicit_assembly_report(self) -> None:
        self.caption_report.unlink()
        with self.assertRaises(ExportError):
            self._inputs()
        inputs = self._inputs(assembly_report=self.assembly)
        self.assertIsNone(inputs.caption_report)
        outcome = create_export(inputs, self.export_root, tools=self.tools)
        self.assertEqual(outcome.validation.status, "passed_with_warnings")
        self.assertTrue(
            any(check.status == "warn" for check in outcome.validation.checks)
        )

    def test_invalid_srt_fails_validation(self) -> None:
        self.srt.write_text("1\nbad timing\nhello\n", encoding="utf-8")
        with self.assertRaises(ExportError) as caught:
            create_export(self._inputs(), self.export_root, tools=self.tools)
        self.assertIn("validation failed", str(caught.exception).lower())

    def test_invalid_vtt_fails_validation(self) -> None:
        self.vtt.write_text("not a vtt", encoding="utf-8")
        with self.assertRaises(ExportError):
            create_export(self._inputs(), self.export_root, tools=self.tools)

    def test_invalid_metadata_json_fails(self) -> None:
        self.transcript.write_text("{oops", encoding="utf-8")
        with self.assertRaises(ExportError):
            self._inputs()

    def test_missing_source_reference_fails(self) -> None:
        self.transcript.write_text(
            json.dumps({"job_id": self.job_id, "source_edl": str(self.case / "gone.json")}),
            encoding="utf-8",
        )
        with self.assertRaises(ExportError):
            self._inputs()

    def test_caption_timestamps_past_video_fail(self) -> None:
        self.srt.write_text(
            "1\n00:00:00,500 --> 00:00:10,500\nToo late\n", encoding="utf-8"
        )
        self.vtt.write_text(
            "WEBVTT\n\n00:00:00.500 --> 00:00:10.500\nToo late\n", encoding="utf-8"
        )
        with self.assertRaises(ExportError):
            create_export(self._inputs(), self.export_root, tools=self.tools)

    def test_duration_mismatch_fails(self) -> None:
        self._write_assembly(10.0)
        with self.assertRaises(ExportError) as caught:
            create_export(self._inputs(), self.export_root, tools=self.tools)
        self.assertIn("duration", str(caught.exception).lower())

    def test_duplicate_export_requires_overwrite(self) -> None:
        first = create_export(self._inputs(), self.export_root, tools=self.tools)
        with self.assertRaises(ExportError) as caught:
            create_export(self._inputs(), self.export_root, tools=self.tools)
        self.assertIn("already exists", str(caught.exception))
        second = create_export(
            self._inputs(), self.export_root, overwrite=True, tools=self.tools
        )
        self.assertEqual(first.package_dir, second.package_dir)
        self.assertTrue((second.package_dir / "manifest.json").is_file())

    def test_failed_validation_leaves_no_package(self) -> None:
        self.srt.write_text("broken", encoding="utf-8")
        with self.assertRaises(ExportError):
            create_export(self._inputs(), self.export_root, tools=self.tools)
        self.assertFalse((self.export_root / self.job_id).exists())

    def test_cli_export(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(
                [
                    "export", self.job_id,
                    "--m5-dir", str(self.m5),
                    "--output-dir", str(self.export_root),
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("passed", buffer.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            duplicate = cli_main(
                [
                    "export", self.job_id,
                    "--m5-dir", str(self.m5),
                    "--output-dir", str(self.export_root),
                ]
            )
        self.assertEqual(duplicate, 2)

    def test_validate_export_reports_warnings(self) -> None:
        result = validate_export(self._inputs(), self.tools)
        self.assertEqual(result.status, "passed")
        self.assertEqual(result.failed, [])


if __name__ == "__main__":
    unittest.main()
