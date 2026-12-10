"""Unit tests for manifest assembly and JSON persistence."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.manifest import build_manifest, new_job_id, write_manifest  # noqa: E402


def _manifest(**overrides):
    values = {
        "job_id": "20261210-120000-abcdef",
        "input_directory": "C:/Videos",
        "recursive": False,
        "ffmpeg_info": {"path": "C:/CapCut/ffmpeg.exe", "version": "ffmpeg version test"},
        "ffprobe_info": {"path": "C:/CapCut/ffprobe.exe", "version": "ffprobe version test"},
        "discovered_files": 2,
        "videos": [{"filename": "a.mp4", "contact_sheet": "C:/out/a.jpg"}],
        "failures": [{"source_path": "C:/Videos/bad.mp4", "error": "no video stream"}],
    }
    values.update(overrides)
    return build_manifest(**values)


class JobIdTests(unittest.TestCase):
    def test_job_id_shape_and_uniqueness(self) -> None:
        first, second = new_job_id(), new_job_id()
        self.assertRegex(first, r"^\d{8}-\d{6}-[0-9a-f]{6}$")
        self.assertNotEqual(first, second)


class ManifestTests(unittest.TestCase):
    def test_summary_counts(self) -> None:
        manifest = _manifest()
        self.assertEqual(manifest["summary"]["discovered_files"], 2)
        self.assertEqual(manifest["summary"]["successful_scans"], 1)
        self.assertEqual(manifest["summary"]["failed_scans"], 1)

    def test_failures_are_preserved(self) -> None:
        manifest = _manifest()
        self.assertEqual(len(manifest["failures"]), 1)
        self.assertEqual(manifest["failures"][0]["source_path"], "C:/Videos/bad.mp4")

    def test_written_file_is_valid_utf8_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "nested" / "manifest.json"
            manifest = _manifest(input_directory="C:/Vidéos/日本語")
            written = write_manifest(manifest, destination)
            self.assertTrue(written.is_file())
            raw = written.read_bytes()
            text = raw.decode("utf-8")
            loaded = json.loads(text)
            self.assertEqual(loaded["input_directory"], "C:/Vidéos/日本語")
            self.assertIn("Vidéos", text)  # not escaped
            self.assertTrue(text.endswith("\n"))

    def test_empty_scan_is_still_valid(self) -> None:
        manifest = _manifest(discovered_files=0, videos=[], failures=[])
        self.assertEqual(manifest["summary"]["successful_scans"], 0)
        self.assertEqual(manifest["videos"], [])


if __name__ == "__main__":
    unittest.main()
