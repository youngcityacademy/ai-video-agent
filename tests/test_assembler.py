"""Integration tests for sequence assembly, verification and reporting."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import video_agent.assembler as assembler_module  # noqa: E402
from video_agent.assembly import load_edl  # noqa: E402
from video_agent.assembler import AssemblyFailed, assemble, build_prep  # noqa: E402
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.main import main as cli_main  # noqa: E402
from video_agent.media_scanner import MediaProbeError, probe_media  # noqa: E402
from video_agent.normalization import NormalizationError  # noqa: E402


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _make_video(ffmpeg: Path, destination: Path, *, size: str = "320x240", duration: int = 3, audio: bool = True) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    command += ["-c:v", "mpeg4"]
    command += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    command += [str(destination)]
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


class AssemblerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.first = cls.root / "media" / "first.mp4"
        cls.second = cls.root / "media" / "second.mp4"
        cls.silent = cls.root / "media" / "silent.mp4"
        _make_video(cls.tools.ffmpeg, cls.first, size="320x240")
        _make_video(cls.tools.ffmpeg, cls.second, size="480x270")
        _make_video(cls.tools.ffmpeg, cls.silent, size="320x240", audio=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def _entry(self, index: int, path: Path | None = None, *, status: str = "success", error: str | None = None) -> dict:
        return {
            "clip_index": index,
            "clip_name": f"clip {index}",
            "status": status,
            "output_path": str(path) if path else None,
            "output_duration_seconds": 3.0 if path else None,
            "error": error,
        }

    def _edl(self, name: str = "edl.json", entries: list[dict] | None = None) -> Path:
        document = {
            "job_id": "m3-integration",
            "milestone": "M3",
            "clips": entries
            if entries is not None
            else [
                self._entry(0, self.first),
                self._entry(1, self.second),
                self._entry(2, status="failed", error="source was corrupt"),
                self._entry(3, self.silent),
            ],
        }
        path = self.root / name
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def test_build_prep_establishes_profile(self) -> None:
        prep = build_prep(load_edl(self._edl()), self.tools)
        self.assertEqual((prep.target.width, prep.target.height), (480, 270))
        self.assertEqual(prep.target.fps, 10.0)
        self.assertEqual(prep.codec, "h264_mf")
        self.assertEqual(len(prep.clip_infos), 3)

    def test_assemble_produces_verified_review_video(self) -> None:
        edl = self._edl()
        hashes = {path: _sha256(path) for path in (self.first, self.second, self.silent, edl)}
        output = self.root / "out_success"
        outcome = assemble(build_prep(load_edl(edl), self.tools), self.tools, output)

        self.assertTrue(outcome.final_path.is_file())
        info = probe_media(self.tools.ffprobe, outcome.final_path)
        self.assertEqual((info.width, info.height), (480, 270))
        self.assertIsNotNone(info.audio_codec)
        self.assertAlmostEqual(info.duration_seconds or 0, 9.0, delta=1.5)

        report = json.loads(outcome.report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["status"], "success")
        self.assertEqual(report["summary"]["assembled"], 3)
        self.assertEqual(report["summary"]["skipped_failed"], 1)
        self.assertEqual([row["clip_index"] for row in report["clips"]], [0, 1, 3])
        self.assertEqual(report["skipped"][0]["clip_index"], 2)
        self.assertIn("error", report["skipped"][0])
        self.assertEqual(report["final_output"]["width"], 480)

        for path, digest in hashes.items():
            self.assertEqual(_sha256(path), digest, f"{path.name} changed")

    def test_previous_outputs_are_never_overwritten(self) -> None:
        output = self.root / "out_duplicate"
        prep = build_prep(load_edl(self._edl()), self.tools)
        first = assemble(prep, self.tools, output)
        second = assemble(prep, self.tools, output)
        self.assertNotEqual(first.job_dir, second.job_dir)
        self.assertTrue(first.final_path.is_file())
        self.assertTrue(second.final_path.is_file())

    def test_relative_output_directory_works(self) -> None:
        import os

        old_cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old_cwd)
        prep = build_prep(load_edl(self._edl()), self.tools)
        outcome = assemble(prep, self.tools, Path("out_relative") / "nested")
        self.assertTrue(outcome.final_path.is_file())
        self.assertTrue(outcome.final_path.is_absolute())

    def test_strict_mode_rejects_failed_entries(self) -> None:
        from video_agent.assembly import AssemblyError

        with self.assertRaises(AssemblyError):
            load_edl(self._edl(), strict=True)

    def test_normalization_failure_aborts_and_cleans_up(self) -> None:
        output = self.root / "out_mock_norm"
        prep = build_prep(load_edl(self._edl()), self.tools)
        original = assembler_module.normalize_clip
        calls = {"count": 0}

        def flaky(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise NormalizationError("simulated normalization failure")
            return original(*args, **kwargs)

        with mock.patch.object(assembler_module, "normalize_clip", side_effect=flaky):
            with self.assertRaises(AssemblyFailed):
                assemble(prep, self.tools, output)

        job_dir = next(output.glob("*"))
        self.assertFalse((job_dir / "review.mp4").exists())
        self.assertFalse((job_dir / "review.partial.mp4").exists())
        self.assertFalse((job_dir / "tmp").exists())
        report = json.loads((job_dir / "assembly_report.json").read_text(encoding="utf-8"))
        self.assertIn("simulated normalization failure", report["error"])
        self.assertEqual(report["summary"]["status"], "failed")

    def test_final_verification_failure_cleans_up(self) -> None:
        output = self.root / "out_mock_probe"
        prep = build_prep(load_edl(self._edl()), self.tools)
        with mock.patch.object(
            assembler_module,
            "probe_media",
            side_effect=MediaProbeError("simulated FFprobe failure"),
        ):
            with self.assertRaises(AssemblyFailed):
                assemble(prep, self.tools, output)
        job_dir = next(output.glob("*"))
        self.assertFalse((job_dir / "review.mp4").exists())
        self.assertFalse((job_dir / "review.partial.mp4").exists())

    def test_cli_dry_run_creates_nothing(self) -> None:
        edl = self._edl("dry.json")
        output = self.root / "out_cli_dry"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(
                ["assemble", str(edl), "--dry-run", "--output-dir", str(output)]
            )
        self.assertEqual(code, 0)
        self.assertIn("Target profile", buffer.getvalue())
        self.assertIn("Dry run: nothing was assembled.", buffer.getvalue())
        self.assertFalse(output.exists())

    def test_cli_assemble_run(self) -> None:
        edl = self._edl("cli.json")
        output = self.root / "out_cli_run"
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli_main(["assemble", str(edl), "--output-dir", str(output)])
        self.assertEqual(code, 0)
        job_dir = next(output.glob("*"))
        self.assertTrue((job_dir / "review.mp4").is_file())
        self.assertTrue((job_dir / "assembly_report.json").is_file())

    def test_cli_missing_clip_file_is_rejected(self) -> None:
        edl = self._edl(
            "missing.json",
            entries=[self._entry(0, self.root / "media" / "gone.mp4")],
        )
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = cli_main(["assemble", str(edl), "--dry-run"])
        self.assertEqual(code, 2)
        self.assertIn("missing", stderr.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
