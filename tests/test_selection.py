"""Tests for timestamp parsing, manifest loading and segment validation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.selection import (  # noqa: E402
    ManifestVideo,
    SelectionError,
    build_segment,
    format_preview,
    format_timestamp,
    load_manifest,
    parse_timestamp,
    resolve_video,
)


def _video(index: int = 0, duration: float = 10.0, filename: str = "a.mp4") -> ManifestVideo:
    return ManifestVideo(
        index=index,
        source_path=f"C:/videos/{filename}",
        filename=filename,
        duration=duration,
        width=320,
        height=240,
        contact_sheet=None,
    )


class TimestampTests(unittest.TestCase):
    def test_plain_seconds(self) -> None:
        self.assertEqual(parse_timestamp("90"), 90.0)
        self.assertEqual(parse_timestamp("90.5"), 90.5)
        self.assertEqual(parse_timestamp("0"), 0.0)

    def test_minutes_seconds(self) -> None:
        self.assertEqual(parse_timestamp("1:30"), 90.0)
        self.assertEqual(parse_timestamp("0:05.250"), 5.25)

    def test_hours_minutes_seconds(self) -> None:
        self.assertEqual(parse_timestamp("01:30:05.250"), 5405.25)
        self.assertEqual(parse_timestamp("0:0:1"), 1.0)

    def test_invalid_values_rejected(self) -> None:
        for bad in ("", "   ", "abc", "-5", "1:-5", "1:60", "1:2:60", "1:2:3:4", "nan", "inf"):
            with self.subTest(value=bad), self.assertRaises(SelectionError):
                parse_timestamp(bad)

    def test_format_timestamp(self) -> None:
        self.assertEqual(format_timestamp(5405.25), "01:30:05.250")
        self.assertEqual(format_timestamp(90), "00:01:30.000")


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.first = self.root / "a.mp4"
        self.second = self.root / "sub" / "a.mp4"
        self.second.parent.mkdir()
        for path in (self.first, self.second):
            path.write_bytes(b"x")

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write(self, document: object) -> Path:
        path = self.root / "manifest.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def _entry(self, source: Path, duration: float = 10.0) -> dict:
        return {"source_path": str(source), "filename": source.name, "duration_seconds": duration}

    def test_loads_valid_manifest(self) -> None:
        path = self._write({"videos": [self._entry(self.first), self._entry(self.second)]})
        videos = load_manifest(path)
        self.assertEqual([video.index for video in videos], [0, 1])
        self.assertEqual(videos[0].duration, 10.0)

    def test_missing_videos_key_rejected(self) -> None:
        with self.assertRaises(SelectionError):
            load_manifest(self._write({"nope": []}))

    def test_missing_source_file_rejected(self) -> None:
        path = self._write({"videos": [self._entry(self.root / "gone.mp4")]})
        with self.assertRaises(SelectionError):
            load_manifest(path)

    def test_non_positive_duration_rejected(self) -> None:
        path = self._write({"videos": [self._entry(self.first, duration=0)]})
        with self.assertRaises(SelectionError):
            load_manifest(path)

    def test_unreadable_json_rejected(self) -> None:
        broken = self.root / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SelectionError):
            load_manifest(broken)

    def test_resolve_by_index_filename_and_path(self) -> None:
        path = self._write({"videos": [self._entry(self.first), self._entry(self.second)]})
        videos = load_manifest(path)
        self.assertEqual(resolve_video(videos, "1").index, 1)
        self.assertEqual(resolve_video(videos, str(self.first)).index, 0)
        ambiguous = resolve_video  # same filename twice -> must demand a disambiguator
        with self.assertRaises(SelectionError):
            ambiguous(videos, "a.mp4")

    def test_resolve_out_of_range_and_unknown(self) -> None:
        path = self._write({"videos": [self._entry(self.first)]})
        videos = load_manifest(path)
        with self.assertRaises(SelectionError):
            resolve_video(videos, "5")
        with self.assertRaises(SelectionError):
            resolve_video(videos, "nothing.mp4")


class SegmentTests(unittest.TestCase):
    def test_valid_segment(self) -> None:
        segment = build_segment(_video(), "2", "5")
        self.assertEqual((segment.start, segment.end, segment.duration), (2.0, 5.0, 3.0))

    def test_end_exactly_at_duration_allowed(self) -> None:
        segment = build_segment(_video(), "1", "10")
        self.assertEqual(segment.end, 10.0)

    def test_reversed_zero_and_negative_rejected(self) -> None:
        for start, end in (("5", "2"), ("5", "5"), ("5", "4.999")):
            with self.subTest(start=start, end=end), self.assertRaises(SelectionError):
                build_segment(_video(), start, end)

    def test_out_of_range_rejected(self) -> None:
        for start, end in (("10", "11"), ("11", "12"), ("0", "10.5")):
            with self.subTest(start=start, end=end), self.assertRaises(SelectionError):
                build_segment(_video(), start, end)

    def test_multiple_segments_from_same_source(self) -> None:
        video = _video()
        first = build_segment(video, "0", "1")
        second = build_segment(video, "2", "4")
        self.assertIs(first.video, second.video)
        self.assertNotEqual((first.start, first.end), (second.start, second.end))
        preview = format_preview([first, second])
        self.assertEqual(preview.count("video #0"), 2)


if __name__ == "__main__":
    unittest.main()
