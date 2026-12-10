"""Integration tests for the FFmpeg cutting engine."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.cutter import (  # noqa: E402
    DEFAULT_REENCODE_CODEC,
    CutError,
    choose_mode,
    cut_segment,
)
from video_agent.ffmpeg_manager import FFmpegNotFoundError, FFmpegTools, discover_ffmpeg  # noqa: E402
from video_agent.selection import ManifestVideo, Segment  # noqa: E402


def _tools() -> FFmpegTools:
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _make_video(ffmpeg: Path, destination: Path, duration: int = 5) -> None:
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


class CutterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.source = cls.root / "source.mp4"
        _make_video(cls.tools.ffmpeg, cls.source)
        cls.output = cls.root / "output"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def _segment(self, start: float, end: float, source: Path | None = None) -> Segment:
        video = ManifestVideo(
            index=0,
            source_path=str(source or self.source),
            filename=(source or self.source).name,
            duration=5.0,
            width=320,
            height=240,
            contact_sheet=None,
        )
        return Segment(video=video, start=start, end=end)

    def test_stream_copy(self) -> None:
        result = cut_segment(self.tools, self._segment(1.0, 2.5), self.output, requested_mode="copy")
        self.assertEqual(result.mode, "copy")
        self.assertTrue(result.output_path.is_file())
        self.assertGreater(result.size_bytes, 0)
        self.assertIsNotNone(result.video_codec)

    def test_reencode_with_explicit_codec(self) -> None:
        result = cut_segment(
            self.tools, self._segment(1.0, 2.5), self.output,
            requested_mode="reencode", codec="mpeg4",
        )
        self.assertEqual((result.mode, result.video_codec), ("reencode", "mpeg4"))
        self.assertAlmostEqual(result.duration_seconds or 0, 1.5, delta=0.5)

    def test_default_codec_cuts(self) -> None:
        result = cut_segment(self.tools, self._segment(0.5, 1.5), self.output, requested_mode="reencode")
        self.assertEqual(result.video_codec, "h264")
        self.assertEqual(DEFAULT_REENCODE_CODEC, "h264_mf")

    def test_auto_mode_reencodes_very_short_segments(self) -> None:
        self.assertEqual(
            choose_mode("auto", self.tools.ffprobe, self.source, self._segment(1.0, 1.2)),
            "reencode",
        )

    def test_auto_mode_returns_a_valid_mode(self) -> None:
        self.assertIn(
            choose_mode("auto", self.tools.ffprobe, self.source, self._segment(1.0, 3.0)),
            {"copy", "reencode"},
        )

    def test_existing_outputs_are_never_overwritten(self) -> None:
        segment = self._segment(2.0, 3.0)
        first = cut_segment(self.tools, segment, self.output, requested_mode="copy")
        original = _sha256(first.output_path)
        second = cut_segment(self.tools, segment, self.output, requested_mode="copy")
        self.assertNotEqual(first.output_path, second.output_path)
        self.assertEqual(_sha256(first.output_path), original)

    def test_paths_with_spaces_and_unicode(self) -> None:
        source = self.root / "vidéo space tëst" / "clip ünïcode.mp4"
        _make_video(self.tools.ffmpeg, source, duration=2)
        result = cut_segment(self.tools, self._segment(0.2, 1.0, source=source), self.output, requested_mode="reencode", codec="mpeg4")
        self.assertTrue(result.output_path.is_file())
        self.assertIn("ünïcode", result.output_path.name)

    def test_missing_ffmpeg_raises_cut_error(self) -> None:
        broken = FFmpegTools(
            ffmpeg=Path("C:/definitely/not/ffmpeg.exe"),
            ffprobe=self.tools.ffprobe,
            ffmpeg_version="none",
            ffprobe_version=self.tools.ffprobe_version,
        )
        with self.assertRaises(CutError):
            cut_segment(broken, self._segment(1.0, 2.0), self.output, requested_mode="copy")

    def test_ffmpeg_failure_leaves_no_partial_output(self) -> None:
        corrupt = self.root / "corrupt.mp4"
        corrupt.write_bytes(b"not a video")
        before = set(self.output.glob("*")) if self.output.exists() else set()
        with self.assertRaises(CutError):
            cut_segment(self.tools, self._segment(0.0, 1.0, source=corrupt), self.output, requested_mode="copy")
        after = set(self.output.glob("*")) if self.output.exists() else set()
        self.assertEqual(after - before, set())

    def test_original_footage_is_untouched(self) -> None:
        before_hash = _sha256(self.source)
        before_mtime = self.source.stat().st_mtime
        cut_segment(self.tools, self._segment(1.0, 2.0), self.output, requested_mode="copy")
        self.assertEqual(_sha256(self.source), before_hash)
        self.assertEqual(self.source.stat().st_mtime, before_mtime)


if __name__ == "__main__":
    unittest.main()
