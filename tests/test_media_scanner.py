"""Unit and integration tests for media discovery and FFprobe parsing."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.manifest import build_manifest, write_manifest  # noqa: E402
from video_agent.media_scanner import (  # noqa: E402
    MediaProbeError,
    discover_media,
    parse_frame_rate,
    probe_media,
)


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _make_video(ffmpeg: Path, destination: Path, duration: int = 2) -> None:
    command = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size=320x240:rate=10:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration}",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        "-shortest",
        str(destination),
    ]
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


class FrameRateTests(unittest.TestCase):
    def test_rational_rate(self) -> None:
        self.assertEqual(parse_frame_rate("30000/1001"), 29.97)

    def test_invalid_values(self) -> None:
        self.assertIsNone(parse_frame_rate(None))
        self.assertIsNone(parse_frame_rate("0/0"))
        self.assertIsNone(parse_frame_rate("nonsense"))


class DiscoveryTests(unittest.TestCase):
    def test_case_insensitive_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("clip.MP4", "clip.MoV", "notes.txt", "archive.mkv"):
                (root / name).write_bytes(b"x")
            found = [path.name for path in discover_media(root)]
            self.assertEqual(found, ["archive.mkv", "clip.MoV", "clip.MP4"])

    def test_recursive_scan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "top.mp4").write_bytes(b"x")
            nested = root / "nested"
            nested.mkdir()
            (nested / "inner.webm").write_bytes(b"x")
            self.assertEqual(len(discover_media(root)), 1)
            self.assertEqual(len(discover_media(root, recursive=True)), 2)

    def test_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(discover_media(temporary), [])

    def test_missing_directory_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            discover_media("C:/definitely/not/here")


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.video = cls.root / "sample.mp4"
        _make_video(cls.tools.ffmpeg, cls.video)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def test_probe_reads_video_audio_and_file_metadata(self) -> None:
        info = probe_media(self.tools.ffprobe, self.video)
        self.assertEqual(info.width, 320)
        self.assertEqual(info.height, 240)
        self.assertEqual(info.video_codec, "mpeg4")
        self.assertEqual(info.frame_rate, 10.0)
        self.assertAlmostEqual(info.duration_seconds or 0, 2.0, delta=0.5)
        self.assertEqual(info.audio_codec, "aac")
        self.assertIsNotNone(info.audio_sample_rate)
        self.assertGreater(info.size_bytes, 0)
        self.assertEqual(info.extension, ".mp4")

    def test_corrupted_media_raises_probe_error(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"this is not a video")
        with self.assertRaises(MediaProbeError):
            probe_media(self.tools.ffprobe, broken)

    def test_missing_file_raises_probe_error(self) -> None:
        with self.assertRaises(MediaProbeError):
            probe_media(self.tools.ffprobe, self.root / "absent.mp4")

    def test_scan_pipeline_keeps_failures_in_manifest(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"not a video")
        videos, failures = [], []
        for path in discover_media(self.root):
            try:
                videos.append(probe_media(self.tools.ffprobe, path).to_dict())
            except MediaProbeError as exc:
                failures.append({"source_path": str(path), "error": str(exc)})
        self.assertEqual(len(videos), 1)
        self.assertEqual(len(failures), 1)

        manifest = build_manifest(
            job_id="test-job",
            input_directory=str(self.root),
            recursive=False,
            ffmpeg_info={"path": str(self.tools.ffmpeg), "version": self.tools.ffmpeg_version},
            ffprobe_info={"path": str(self.tools.ffprobe), "version": self.tools.ffprobe_version},
            discovered_files=2,
            videos=videos,
            failures=failures,
        )
        written = write_manifest(manifest, self.root / "manifest.json")
        self.assertTrue(written.is_file())


if __name__ == "__main__":
    unittest.main()
