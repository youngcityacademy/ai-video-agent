"""Tests for M3 EDL loading and assembly planning (pure, no FFmpeg)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.assembly import (  # noqa: E402
    AssemblyError,
    format_plan,
    load_edl,
)


class EdlLoadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.clips = []
        for index in range(3):
            path = self.root / f"clip_{index}.mp4"
            path.write_bytes(b"x")
            self.clips.append(path)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _entry(self, index: int, status: str = "success", **overrides) -> dict:
        entry = {
            "clip_index": index,
            "clip_name": f"clip {index}",
            "status": status,
            "output_path": str(self.clips[index]) if status == "success" else None,
            "output_duration_seconds": 1.5 if status == "success" else None,
            "error": None if status == "success" else "boom",
        }
        entry.update(overrides)
        return entry

    def _edl(self, entries: list[dict], **extra) -> Path:
        document = {"job_id": "m3-job", "milestone": "M3", "clips": entries}
        document.update(extra)
        path = self.root / "edl.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def test_successful_clips_are_ordered_and_failures_skipped(self) -> None:
        path = self._edl(
            [self._entry(2), self._entry(1, status="failed"), self._entry(0)]
        )
        plan = load_edl(path)
        self.assertEqual([clip.clip_index for clip in plan.clips], [0, 2])
        self.assertEqual([clip.position for clip in plan.clips], [0, 1])
        self.assertEqual([skipped.clip_index for skipped in plan.skipped], [1])
        self.assertEqual(plan.edl_job_id, "m3-job")

    def test_strict_mode_rejects_failed_entries(self) -> None:
        path = self._edl([self._entry(0), self._entry(1, status="failed")])
        with self.assertRaises(AssemblyError):
            load_edl(path, strict=True)

    def test_missing_success_file_is_never_silently_omitted(self) -> None:
        path = self._edl([self._entry(0, output_path=str(self.root / "gone.mp4"))])
        with self.assertRaises(AssemblyError):
            load_edl(path)

    def test_malformed_inputs_rejected(self) -> None:
        cases = {
            "bad json": "{oops",
            "not object": "[]",
            "no clips": json.dumps({"milestone": "M3"}),
            "wrong milestone": json.dumps({"milestone": "M2", "clips": []}),
            "unknown status": json.dumps({"clips": [{"clip_index": 0, "status": "maybe"}]}),
            "no clip index": json.dumps({"clips": [{"status": "success", "output_path": str(self.clips[0])}]}),
            "duplicate index": json.dumps(
                {
                    "clips": [
                        self._entry(0),
                        self._entry(0, output_path=str(self.clips[1])),
                    ]
                }
            ),
            "all failed": json.dumps({"clips": [self._entry(0, status="failed")]}),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                path = self.root / f"{label.replace(' ', '_')}.json"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(AssemblyError):
                    load_edl(path)

    def test_plan_text_mentions_clips_and_skips(self) -> None:
        plan = load_edl(self._edl([self._entry(0), self._entry(1, status="failed")]))
        text = format_plan(plan)
        self.assertIn("clip_0.mp4", text)
        self.assertIn("skipped failed M3 clips (1)", text)
        self.assertIn("boom", text)


if __name__ == "__main__":
    unittest.main()
