"""Tests for the M8/M9 combined analysis boundary and the analyze CLI."""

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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.edit_analysis import load_transcript  # noqa: E402
from video_agent.edit_plan import build_plan, write_plan  # noqa: E402
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.main import main as cli_main  # noqa: E402
from video_agent.visual_integration import (  # noqa: E402
    VisualIntegrationError,
    align_segments,
    build_combined_report,
    load_combined_report,
)

ALLOWED_CATEGORIES = {
    "speech_across_scene_change",
    "scene_change_near_sentence_boundary",
    "visual_interruption_during_speech",
    "low_visual_variation_during_speech",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _visual(duration: float = 20.0) -> dict:
    frames = [
        {
            "index": index,
            "timestamp": float(index),
            "brightness": 50.0,
            "max_luma": 200,
            "histogram": [0.0625] * 16,
            "difference_from_previous": None if index == 0 else 0.2,
        }
        for index in range(int(duration))
    ]
    return {
        "schema": "video_agent.visual_analysis",
        "schema_version": 1,
        "milestone": "M9",
        "job_id": "vis-1",
        "created_at": "x",
        "source": {"path": "C:/v/clip.mp4"},
        "media": {"duration_seconds": duration, "width": 320, "height": 240},
        "frames": frames,
        "scenes": [
            {"scene_index": 0, "start": 0.0, "end": 6.0, "duration": 6.0,
             "frame_indices": list(range(6)), "mean_brightness": 50.0, "entry_score": 0.0},
            {"scene_index": 1, "start": 6.0, "end": 20.0, "duration": 14.0,
             "frame_indices": list(range(6, 20)), "mean_brightness": 50.0, "entry_score": 0.8},
        ],
        "black_frames": [
            {"start": 2.0, "end": 3.0, "duration": 1.0, "classification": "near_black",
             "extent": "extended", "threshold": 24, "measurements": {},
             "confidence": "medium", "note": ""}
        ],
        "freeze_candidates": [],
    }


def _transcript(root: Path) -> Path:
    document = {
        "schema_version": 1,
        "job_id": "t-job",
        "source_edl": "C:/x/edl.json",
        "clips": [
            {
                "clip_id": "clip_000", "clip_index": 0,
                "source_path": "C:/v/a.mp4", "duration": 10.0, "status": "success",
                "segments": [
                    {"id": 0, "start": 1.5, "end": 5.5, "text": "long speech inside one scene"},
                    {"id": 1, "start": 5.6, "end": 8.0, "text": "spans the boundary"},
                ],
            },
            {
                "clip_id": "clip_001", "clip_index": 1,
                "source_path": "C:/v/b.mp4", "duration": 10.0, "status": "success",
                "segments": [{"id": 0, "start": 0.5, "end": 1.5, "text": "second clip"}],
            },
        ],
    }
    path = root / "transcript.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _assembly(root: Path, video: Path) -> Path:
    document = {
        "clips": [
            {"position": 0, "clip_index": 0, "normalized_duration_seconds": 10.0},
            {"position": 1, "clip_index": 1, "normalized_duration_seconds": 10.0},
        ],
        "final_output": {"path": str(video), "duration_seconds": 20.0},
    }
    path = root / "assembly_report.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.transcript = load_transcript(_transcript(self.root))
        self.visual = _visual()

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_alignment_with_assembly_report(self) -> None:
        segments, alignment = align_segments(
            self.transcript, assembly_report=_assembly(self.root, self.root / "review.mp4")
        )
        self.assertEqual(alignment["method"], "assembly_report")
        second_clip = next(s for s in segments if s["clip_index"] == 1)
        self.assertEqual(second_clip["start"], 10.5)

    def test_alignment_without_report_warns(self) -> None:
        segments, alignment = align_segments(self.transcript)
        self.assertEqual(alignment["method"], "sequential_estimate")
        self.assertTrue(alignment["warnings"])
        self.assertEqual(segments[0]["clip_index"], 0)
        self.assertEqual(segments[-1]["start"], 10.5)

    def test_findings_are_traceable_and_honest(self) -> None:
        document = build_combined_report(self.visual, self.transcript)
        self.assertEqual(document["schema"], "video_agent.combined_analysis")
        self.assertEqual(document["schema_version"], 1)
        categories = {finding["category"] for finding in document["findings"]}
        self.assertIn("speech_across_scene_change", categories)
        self.assertIn("scene_change_near_sentence_boundary", categories)
        self.assertIn("visual_interruption_during_speech", categories)
        self.assertIn("low_visual_variation_during_speech", categories)
        self.assertTrue(categories <= ALLOWED_CATEGORIES)
        for finding in document["findings"]:
            self.assertTrue(finding["segment_ids"])
            self.assertGreaterEqual(finding["start"], 0)
            self.assertGreaterEqual(finding["end"], finding["start"])
            self.assertTrue(finding["evidence"])
            self.assertTrue(finding["explanation"])
            self.assertIn(finding["confidence"], {"high", "medium", "low"})

    def test_associations_link_scenes_and_segments(self) -> None:
        document = build_combined_report(self.visual, self.transcript)
        self.assertTrue(document["associations"])
        first = document["associations"][0]
        self.assertEqual(first["scene_index"], 0)
        self.assertIn("clip_000/s000", first["segment_ids"])
        self.assertGreater(first["overlap_seconds"], 0)

    def test_existing_m8_plan_is_not_modified(self) -> None:
        plan_path = write_plan(
            build_plan(_transcript(self.root), created_at="x", job_id="fixed"),
            self.root / "m8" / "plan.json",
        )
        before = _sha256(plan_path)
        build_combined_report(self.visual, self.transcript)
        self.assertEqual(_sha256(plan_path), before)

    def test_load_combined_report_validates(self) -> None:
        with self.assertRaises(VisualIntegrationError):
            load_combined_report(self.root / "absent.json")
        bad = self.root / "bad.json"
        bad.write_text(json.dumps({"schema": "other", "schema_version": 1}), encoding="utf-8")
        with self.assertRaises(VisualIntegrationError):
            load_combined_report(bad)


class AnalyzeCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.tools = discover_ffmpeg()
        except FFmpegNotFoundError as exc:
            raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.video = self.root / "clip.mp4"
        subprocess.run(
            [
                str(self.tools.ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(self.video),
            ],
            capture_output=True, text=True, timeout=180, check=True,
        )
        transcript = {
            "schema_version": 1, "job_id": "cli-job", "source_edl": "C:/x/edl.json",
            "clips": [
                {
                    "clip_id": "clip_000", "clip_index": 0,
                    "source_path": str(self.video), "duration": 2.0, "status": "success",
                    "segments": [{"id": 0, "start": 0.2, "end": 1.4, "text": "hello there"}],
                }
            ],
        }
        self.transcript = self.root / "transcript.json"
        self.transcript.write_text(json.dumps(transcript), encoding="utf-8")

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_analyze_end_to_end(self) -> None:
        output = self.root / "m9"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
            code = cli_main(
                [
                    "analyze", str(self.video),
                    "--transcript", str(self.transcript),
                    "--interval", "0.5",
                    "--output-dir", str(output),
                ]
            )
        self.assertEqual(code, 0, buffer.getvalue())
        job = next(output.glob("*"))
        self.assertTrue((job / "visual_report.json").is_file())
        combined = load_combined_report(job / "combined_report.json")
        self.assertEqual(combined["transcript"]["job_id"], "cli-job")
        self.assertGreaterEqual(combined["summary"]["segments"], 1)

    def test_analyze_missing_transcript_fails(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli_main(
                [
                    "analyze", str(self.video),
                    "--transcript", str(self.root / "absent.json"),
                    "--output-dir", str(self.root / "m9bad"),
                ]
            )
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
