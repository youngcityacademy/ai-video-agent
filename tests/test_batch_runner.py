"""Integration tests for batch execution and the combined EDL."""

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

import video_agent.batch_runner as batch_runner  # noqa: E402
import video_agent.cutter as cutter_module  # noqa: E402
from video_agent.batch import load_batch_job  # noqa: E402
from video_agent.batch_runner import run_batch  # noqa: E402
from video_agent.cutter import CutError  # noqa: E402
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.main import main as cli_main  # noqa: E402
from video_agent.media_scanner import MediaProbeError, probe_media  # noqa: E402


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
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


class BatchRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.first = cls.root / "input" / "first.mp4"
        cls.second = cls.root / "input" / "second.mp4"
        _make_video(cls.tools.ffmpeg, cls.first)
        _make_video(cls.tools.ffmpeg, cls.second)
        cls.corrupt = cls.root / "input" / "corrupt.mp4"
        cls.corrupt.write_bytes(b"not a video")

        videos = [
            probe_media(cls.tools.ffprobe, cls.first).to_dict(),
            probe_media(cls.tools.ffprobe, cls.second).to_dict(),
            {"source_path": str(cls.corrupt), "filename": "corrupt.mp4", "duration_seconds": 5.0},
        ]
        cls.manifest_path = cls.root / "manifest.json"
        cls.manifest_path.write_text(json.dumps({"videos": videos}), encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def _job(self, clips: list[dict], **overrides) -> Path:
        document = {"manifest": str(self.manifest_path), "clips": clips, **overrides}
        path = self.root / f"job_{len(list(self.root.glob('job_*.json')))}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def test_full_batch_run(self) -> None:
        job_path = self._job(
            [
                {"video": 0, "start": "0.5", "end": "2", "name": "first_copy", "mode": "copy"},
                {"video": 0, "start": "2", "end": "3.5"},
                {"video": 1, "start": "0.5", "end": "2", "name": "clip ünïcode"},
                {"video": 1, "start": "2", "end": "3", "mode": "reencode", "codec": "mpeg4"},
            ]
        )
        hashes = {path: _sha256(path) for path in (self.first, self.second)}
        output = self.root / "out_full"
        outcome = run_batch(load_batch_job(job_path), self.tools, output)

        self.assertEqual((outcome.succeeded, outcome.failed), (4, 0))
        clips = list((outcome.job_dir / "clips").glob("*.mp4"))
        edits = list((outcome.job_dir / "edit_lists").glob("*.edit.json"))
        self.assertEqual(len(clips), 4)
        self.assertEqual(len(edits), 4)
        self.assertTrue(any(clip.name == "first_copy.mp4" for clip in clips))

        edl_text = outcome.edl_path.read_text(encoding="utf-8")
        edl = json.loads(edl_text)
        self.assertEqual(edl["milestone"], "M3")
        self.assertEqual(edl["summary"], {"requested_clips": 4, "succeeded": 4, "failed": 0})
        self.assertEqual(len(edl["sources"]), 2)
        self.assertIn("clip ünïcode", edl_text)  # UTF-8, not escaped
        for entry in edl["clips"]:
            self.assertEqual(entry["status"], "success")
            self.assertIn(entry["resolved_mode"], {"copy", "reencode"})
            self.assertTrue(Path(entry["output_path"]).is_file())
            self.assertTrue(Path(entry["edit_list_path"]).is_file())
            self.assertGreater(entry["output_duration_seconds"], 0)

        for path, digest in hashes.items():
            self.assertEqual(_sha256(path), digest)

    def test_partial_failure_continues(self) -> None:
        job_path = self._job(
            [
                {"video": 2, "start": "0", "end": "1"},  # corrupt source
                {"video": 0, "start": "0.5", "end": "1.5"},
            ]
        )
        output = self.root / "out_partial"
        outcome = run_batch(load_batch_job(job_path), self.tools, output)
        self.assertEqual((outcome.succeeded, outcome.failed), (1, 1))
        edl = json.loads(outcome.edl_path.read_text(encoding="utf-8"))
        failed = [entry for entry in edl["clips"] if entry["status"] == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("FFmpeg failed", failed[0]["error"])
        self.assertEqual(len(list((outcome.job_dir / "clips").glob("*.mp4"))), 1)

    def test_ffmpeg_failure_is_recorded_and_others_continue(self) -> None:
        job_path = self._job(
            [
                {"video": 0, "start": "0.5", "end": "1"},
                {"video": 0, "start": "1.5", "end": "2"},
            ]
        )
        original = batch_runner.cut_segment

        def flaky(tools, segment, output_dir, **kwargs):
            if kwargs.get("segment_index") == 1:
                raise CutError("simulated FFmpeg crash")
            return original(tools, segment, output_dir, **kwargs)

        with mock.patch.object(batch_runner, "cut_segment", side_effect=flaky):
            outcome = run_batch(load_batch_job(job_path), self.tools, self.root / "out_mock_ffmpeg")
        self.assertEqual((outcome.succeeded, outcome.failed), (1, 1))

    def test_ffprobe_failure_is_recorded(self) -> None:
        job_path = self._job([{"video": 0, "start": "0.5", "end": "1"}])
        output = self.root / "out_mock_ffprobe"
        with mock.patch.object(
            cutter_module,
            "probe_media",
            side_effect=MediaProbeError("simulated FFprobe failure"),
        ):
            outcome = run_batch(load_batch_job(job_path), self.tools, output)
        self.assertEqual((outcome.succeeded, outcome.failed), (0, 1))
        self.assertEqual(list((outcome.job_dir / "clips").glob("*")), [])

    def test_existing_job_outputs_are_protected(self) -> None:
        job_path = self._job([{"video": 0, "start": "0.5", "end": "1"}], job_id="dup-job")
        root = self.root / "out_dup"
        first = run_batch(load_batch_job(job_path), self.tools, root)
        second = run_batch(load_batch_job(job_path), self.tools, root)
        self.assertEqual(first.job_dir.name, "dup-job")
        self.assertEqual(second.job_dir.name, "dup-job_1")
        self.assertTrue(first.edl_path.is_file())
        self.assertTrue(second.edl_path.is_file())

    def test_identical_clip_specs_get_unique_outputs(self) -> None:
        job_path = self._job(
            [
                {"video": 0, "start": "0.5", "end": "1"},
                {"video": 0, "start": "0.5", "end": "1"},
            ]
        )
        outcome = run_batch(load_batch_job(job_path), self.tools, self.root / "out_unique")
        self.assertEqual(outcome.succeeded, 2)
        paths = {entry["output_path"] for entry in json.loads(outcome.edl_path.read_text(encoding="utf-8"))["clips"]}
        self.assertEqual(len(paths), 2)

    def test_cli_dry_run_creates_nothing(self) -> None:
        job_path = self._job([{"video": 0, "start": "0.5", "end": "1"}])
        output = self.root / "out_cli_dry"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(["batch", str(job_path), "--dry-run", "--output-dir", str(output)])
        self.assertEqual(code, 0)
        self.assertIn("Dry run: nothing was cut.", buffer.getvalue())
        self.assertFalse(output.exists())

    def test_cli_batch_run(self) -> None:
        job_path = self._job([{"video": 0, "start": "0.5", "end": "1"}])
        output = self.root / "out_cli_run"
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli_main(["batch", str(job_path), "--output-dir", str(output)])
        self.assertEqual(code, 0)
        job_dirs = list(output.glob("*"))
        self.assertEqual(len(job_dirs), 1)
        self.assertTrue((job_dirs[0] / "edl.json").is_file())

    def test_cli_partial_failure_exit_code(self) -> None:
        job_path = self._job(
            [
                {"video": 2, "start": "0", "end": "1"},
                {"video": 0, "start": "0.5", "end": "1"},
            ]
        )
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli_main(["batch", str(job_path), "--output-dir", str(self.root / "out_cli_fail")])
        self.assertEqual(code, 1)

    def test_cli_invalid_job_exit_code(self) -> None:
        bad = self.root / "bad_job.json"
        bad.write_text("{oops", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            code = cli_main(["batch", str(bad), "--dry-run"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
