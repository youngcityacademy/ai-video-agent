"""Tests for the versioned visual report: validation, serialization, CLI review."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.main import main as cli_main  # noqa: E402
from video_agent.visual_report import (  # noqa: E402
    VisualReportError,
    build_report,
    format_review,
    load_report,
    validate_report,
    write_report,
)


def _analysis() -> dict:
    frames = [
        {
            "index": index,
            "timestamp": float(index),
            "brightness": 50.0,
            "max_luma": 200,
            "histogram": [0.0625] * 16,
            "difference_from_previous": None if index == 0 else 0.5,
        }
        for index in range(10)
    ]
    return {
        "source": {"path": "C:/v/clip.mp4", "resolved": "C:/v/clip.mp4"},
        "media": {
            "source_path": "C:/v/clip.mp4",
            "size_bytes": 10,
            "duration_seconds": 10.0,
            "width": 320,
            "height": 240,
            "frame_rate": 10.0,
            "average_frame_rate": 10.0,
            "variable_frame_rate": False,
            "video_codec": "mpeg4",
            "pixel_format": "yuv420p",
            "frame_count": 100,
            "rotation": 0,
            "has_audio": True,
            "audio_codec": "aac",
            "audio_duration_seconds": 10.0,
        },
        "sampling": {
            "interval_seconds": 1.0, "max_frames": 12, "thumb_width": 320,
            "requested": 10, "sampled": 10,
        },
        "frames": frames,
        "scene_boundaries": [
            {"timestamp": 5.0, "score": 0.8, "classification": "strong",
             "accepted": True, "reason": "sampled-frame change above threshold"}
        ],
        "scenes": [
            {"scene_index": 0, "start": 0.0, "end": 5.0, "duration": 5.0,
             "frame_indices": list(range(5)), "mean_brightness": 50.0, "entry_score": 0.0},
            {"scene_index": 1, "start": 5.0, "end": 10.0, "duration": 5.0,
             "frame_indices": list(range(5, 10)), "mean_brightness": 50.0, "entry_score": 0.8},
        ],
        "black_frames": [],
        "freeze_candidates": [],
        "representative_frames": [
            {"scene_index": 0, "frame_index": 0, "timestamp": 0.0,
             "path": "frames/scene_000_0.jpg", "reason": "first frame of the scene",
             "brightness": 50.0}
        ],
        "continuity": [],
        "warnings": [],
        "processing": {"inspection_seconds": 0.1},
    }


class ReportValidationTests(unittest.TestCase):
    def test_build_report_passes_validation(self) -> None:
        document = build_report("job-1", _analysis(), created_at="2026-01-01T00:00:00+00:00")
        self.assertEqual(document["schema"], "video_agent.visual_analysis")
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["milestone"], "M9")
        self.assertEqual(document["validation"]["status"], "passed")
        self.assertTrue(all(c["status"] == "pass" for c in document["validation"]["checks"]))

    def test_out_of_bounds_timestamp_fails(self) -> None:
        analysis = _analysis()
        analysis["frames"][0]["timestamp"] = 999.0
        checks = {c["name"]: c for c in validate_report(build_report("j", analysis))}
        self.assertEqual(checks["timestamps within the video"]["status"], "fail")

    def test_unordered_scenes_fail(self) -> None:
        analysis = _analysis()
        analysis["scenes"][0]["end"] = 12.0
        checks = {c["name"]: c for c in validate_report(build_report("j", analysis))}
        self.assertEqual(checks["scenes are ordered and non-overlapping"]["status"], "fail")

    def test_bad_representative_scene_reference_fails(self) -> None:
        analysis = _analysis()
        analysis["representative_frames"][0]["scene_index"] = 99
        checks = {c["name"]: c for c in validate_report(build_report("j", analysis))}
        self.assertEqual(checks["representative frames reference scenes"]["status"], "fail")

    def test_missing_representative_files_can_be_checked(self) -> None:
        document = build_report("j", _analysis())
        checks = {c["name"]: c for c in validate_report(document, check_files=True)}
        self.assertEqual(checks["representative frame files exist"]["status"], "fail")

    def test_build_is_deterministic_except_processing(self) -> None:
        first = build_report("j", _analysis(), created_at="2026-01-01T00:00:00+00:00")
        second = build_report("j", _analysis(), created_at="2026-01-01T00:00:00+00:00")
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))


class ReportSerializationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.document = build_report("job-1", _analysis(), created_at="2026-01-01T00:00:00+00:00")

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_round_trip(self) -> None:
        path = write_report(self.document, self.root / "report.json")
        self.assertEqual(load_report(path), self.document)

    def test_never_overwrites(self) -> None:
        first = write_report(self.document, self.root / "report.json")
        original = first.read_bytes()
        second = write_report(self.document, self.root / "report.json")
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), original)

    def test_load_rejects_invalid_documents(self) -> None:
        cases = {
            "malformed": "{oops",
            "wrong schema": json.dumps({"schema": "other", "schema_version": 1}),
            "wrong version": json.dumps(
                {"schema": "video_agent.visual_analysis", "schema_version": 99}
            ),
            "missing sections": json.dumps(
                {"schema": "video_agent.visual_analysis", "schema_version": 1}
            ),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                path = self.root / f"{label.replace(' ', '_')}.json"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(VisualReportError):
                    load_report(path)
        with self.assertRaises(VisualReportError):
            load_report(self.root / "absent.json")

    def test_review_text_and_cli(self) -> None:
        path = write_report(self.document, self.root / "review.json")
        text = format_review(self.document)
        self.assertIn("scenes (2)", text)
        self.assertIn("representative frames", text)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(["visual", "--review", str(path)])
        self.assertEqual(code, 0)
        self.assertIn("Visual report job-1", buffer.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main(["visual", "--review", "C:/missing.json"]), 2)


if __name__ == "__main__":
    unittest.main()
