"""Tests for contact sheet generation, cleanup and output protection."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image  # noqa: E402

from video_agent.contact_sheets import (  # noqa: E402
    ContactSheetError,
    frame_timestamps,
    generate_contact_sheet,
)
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _make_video(ffmpeg: Path, destination: Path, duration: int = 3) -> None:
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={duration}",
        "-c:v", "mpeg4", "-an", str(destination),
    ]
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


class TimestampTests(unittest.TestCase):
    def test_short_video_gets_at_least_two_samples(self) -> None:
        stamps = frame_timestamps(0.5)
        self.assertEqual(len(stamps), 2)
        self.assertTrue(all(0 < stamp < 0.5 for stamp in stamps))

    def test_long_video_is_capped_at_twelve(self) -> None:
        stamps = frame_timestamps(3600)
        self.assertEqual(len(stamps), 12)
        self.assertEqual(stamps, tuple(sorted(stamps)))
        self.assertTrue(all(0 < stamp < 3600 for stamp in stamps))

    def test_max_frames_is_respected(self) -> None:
        self.assertEqual(len(frame_timestamps(600, max_frames=5)), 5)

    def test_unknown_duration_returns_nothing(self) -> None:
        self.assertEqual(frame_timestamps(None), ())
        self.assertEqual(frame_timestamps(0), ())


class ContactSheetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.video = cls.root / "clip.mp4"
        _make_video(cls.tools.ffmpeg, cls.video)
        cls.output = cls.root / "output"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def test_generates_valid_jpeg_sheet(self) -> None:
        sheet = generate_contact_sheet(
            self.tools.ffmpeg, self.video, self.output / "clip.jpg", 3.0
        )
        self.assertTrue(sheet.is_file())
        with Image.open(sheet) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.width % 320, 0)
            self.assertGreater(image.height, 0)

    def test_existing_sheet_is_never_overwritten(self) -> None:
        first = generate_contact_sheet(
            self.tools.ffmpeg, self.video, self.output / "keep.jpg", 3.0
        )
        original = _sha256(first)
        second = generate_contact_sheet(
            self.tools.ffmpeg, self.video, self.output / "keep.jpg", 3.0
        )
        self.assertNotEqual(first, second)
        self.assertEqual(_sha256(first), original)
        self.assertTrue(second.name.startswith("keep_"))

    def test_undecodable_video_raises(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"not a video at all")
        with self.assertRaises(ContactSheetError):
            generate_contact_sheet(
                self.tools.ffmpeg, broken, self.output / "broken.jpg", 2.0
            )

    def test_temporary_files_are_cleaned_up(self) -> None:
        temp_root = Path(tempfile.gettempdir())
        before = {path.name for path in temp_root.glob("video_agent_*")}
        generate_contact_sheet(
            self.tools.ffmpeg, self.video, self.output / "cleanup.jpg", 3.0
        )
        after = {path.name for path in temp_root.glob("video_agent_*")}
        self.assertEqual(after - before, set())

    def test_original_footage_is_untouched(self) -> None:
        before_hash = _sha256(self.video)
        before_mtime = self.video.stat().st_mtime
        generate_contact_sheet(
            self.tools.ffmpeg, self.video, self.output / "preserve.jpg", 3.0
        )
        self.assertEqual(_sha256(self.video), before_hash)
        self.assertEqual(self.video.stat().st_mtime, before_mtime)


if __name__ == "__main__":
    unittest.main()
