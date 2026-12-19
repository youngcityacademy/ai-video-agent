"""Unit tests for FFmpeg discovery and version ordering."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.ffmpeg_manager import (  # noqa: E402
    FFmpegNotFoundError,
    discover_ffmpeg,
    version_key,
)


def _real_tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


class VersionKeyTests(unittest.TestCase):
    def test_numeric_ordering_beats_lexicographic(self) -> None:
        self.assertGreater(version_key("9.10.0"), version_key("9.9.9"))

    def test_non_numeric_names_are_safe(self) -> None:
        self.assertEqual(version_key("beta"), (0,))
        self.assertIsInstance(version_key(""), tuple)


class DiscoveryTests(unittest.TestCase):
    def test_discovers_bundled_pair(self) -> None:
        tools = _real_tools()
        self.assertTrue(tools.ffmpeg.is_file())
        self.assertTrue(tools.ffprobe.is_file())
        self.assertIn("ffmpeg version", tools.ffmpeg_version)
        self.assertIn("ffprobe version", tools.ffprobe_version)

    def test_missing_capcut_root_raises_useful_error(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch("shutil.which", return_value=None):
                with self.assertRaises(FFmpegNotFoundError) as caught:
                    discover_ffmpeg(capcut_root=temporary)
            self.assertIn("No working FFmpeg/FFprobe pair", str(caught.exception))

    def test_oldest_matching_install_is_skipped_for_newest(self) -> None:
        # Isolated from the machine's real CapCut folder and PATH: numeric
        # ordering (9.10 > 9.9) is verified without executing any binary.
        from unittest import mock

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for version in ("9.9.9", "9.10.0"):
                folder = root / version
                folder.mkdir()
                (folder / "ffmpeg.exe").write_bytes(b"stub")
                (folder / "ffprobe.exe").write_bytes(b"stub")
            with mock.patch(
                "video_agent.ffmpeg_manager._run_version",
                side_effect=lambda executable: f"{executable.parent.name} version",
            ):
                discovered = discover_ffmpeg(capcut_root=root)
        self.assertEqual(discovered.ffmpeg.parent.name, "9.10.0")
        self.assertEqual(discovered.ffprobe.parent.name, "9.10.0")

    def test_partial_explicit_paths_rejected(self) -> None:
        with self.assertRaises(FFmpegNotFoundError):
            discover_ffmpeg(ffmpeg_path="C:/does/not/exist.exe")

    def test_path_fallback_when_capcut_is_missing(self) -> None:
        from unittest import mock

        tools = _real_tools()
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch(
                "shutil.which",
                side_effect=lambda name: str(tools.ffmpeg) if name == "ffmpeg" else str(tools.ffprobe),
            ):
                discovered = discover_ffmpeg(capcut_root=temporary)
        self.assertEqual(discovered.ffmpeg, tools.ffmpeg)
        self.assertEqual(discovered.ffprobe, tools.ffprobe)

    def test_explicit_pair_is_honoured(self) -> None:
        tools = _real_tools()
        again = discover_ffmpeg(ffmpeg_path=tools.ffmpeg, ffprobe_path=tools.ffprobe)
        self.assertEqual(again.ffmpeg, tools.ffmpeg)
        self.assertEqual(again.ffprobe, tools.ffprobe)


if __name__ == "__main__":
    unittest.main()
