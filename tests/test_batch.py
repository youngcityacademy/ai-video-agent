"""Tests for batch job descriptor parsing and validation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.batch import (  # noqa: E402
    BatchJobError,
    format_batch_plan,
    load_batch_job,
)


class BatchDescriptorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.first = self.root / "a.mp4"
        self.second = self.root / "sub" / "b.mp4"
        self.second.parent.mkdir()
        for path in (self.first, self.second):
            path.write_bytes(b"x")
        self.manifest = self._write(
            "manifest.json",
            {
                "videos": [
                    {"source_path": str(self.first), "filename": "a.mp4", "duration_seconds": 10.0},
                    {"source_path": str(self.second), "filename": "b.mp4", "duration_seconds": 20.0},
                ]
            },
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write(self, name: str, document: object) -> Path:
        path = self.root / name
        if isinstance(document, str):
            path.write_text(document, encoding="utf-8")
        else:
            path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def _job(self, document: object) -> Path:
        return self._write("job.json", document)

    def _valid(self, **overrides) -> dict:
        document = {
            "manifest": "manifest.json",
            "clips": [{"video": 0, "start": "1", "end": "2"}],
        }
        document.update(overrides)
        return document

    def test_minimal_job_uses_defaults(self) -> None:
        job = load_batch_job(self._job(self._valid()))
        self.assertEqual(len(job.clips), 1)
        clip = job.clips[0]
        self.assertEqual((clip.mode, clip.codec), ("auto", "h264_mf"))
        self.assertIsNone(clip.name)
        self.assertIsNone(job.job_id)
        self.assertEqual(job.manifest_path, self.manifest.resolve())

    def test_full_job_with_overrides(self) -> None:
        job = load_batch_job(
            self._job(
                self._valid(
                    job_id="my-job-1",
                    mode="copy",
                    codec="mpeg4",
                    output_dir="out",
                    clips=[
                        {"video": 0, "start": "0:01", "end": "0:02", "name": "first"},
                        {
                            "video": "b.mp4", "start": 5, "end": 7.5,
                            "name": "second", "mode": "reencode", "codec": "h264_mf",
                        },
                    ],
                )
            )
        )
        self.assertEqual(job.job_id, "my-job-1")
        self.assertEqual(job.output_dir, (self.root / "out").resolve())
        self.assertEqual(job.clips[0].mode, "copy")
        self.assertEqual(job.clips[1].mode, "reencode")
        self.assertEqual(job.clips[1].segment.video.index, 1)
        self.assertEqual(job.clips[1].segment.duration, 2.5)
        self.assertEqual(job.clips[1].name, "second")

    def test_invalid_json_rejected(self) -> None:
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job("{not json"))

    def test_utf8_bom_is_tolerated(self) -> None:
        path = self.root / "bom_job.json"
        path.write_text(
            json.dumps(self._valid()), encoding="utf-8-sig"
        )  # PowerShell 5.1 style
        job = load_batch_job(path)
        self.assertEqual(len(job.clips), 1)

    def test_non_object_rejected(self) -> None:
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job("[]"))

    def test_missing_and_empty_fields_rejected(self) -> None:
        cases = [
            {"clips": [{"video": 0, "start": "1", "end": "2"}]},  # no manifest
            {"manifest": "manifest.json"},  # no clips
            {"manifest": "manifest.json", "clips": []},  # empty clips
            {"manifest": "manifest.json", "clips": [{"start": "1", "end": "2"}]},  # no video
            {"manifest": "manifest.json", "clips": [{"video": 0, "end": "2"}]},  # no start
            {"manifest": "manifest.json", "clips": [{"video": 0, "start": "1"}]},  # no end
        ]
        for index, document in enumerate(cases):
            with self.subTest(case=index), self.assertRaises(BatchJobError):
                load_batch_job(self._job(document))

    def test_unknown_fields_rejected(self) -> None:
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job(self._valid(mystery=1)))
        with self.assertRaises(BatchJobError):
            load_batch_job(
                self._job(self._valid(clips=[{"video": 0, "start": "1", "end": "2", "x": 1}]))
            )

    def test_invalid_timestamps_rejected(self) -> None:
        for start, end in (("1:60", "2:00"), ("abc", "2"), ("-1", "2")):
            with self.subTest(start=start), self.assertRaises(BatchJobError):
                load_batch_job(
                    self._job(self._valid(clips=[{"video": 0, "start": start, "end": end}]))
                )

    def test_invalid_segment_boundaries_rejected(self) -> None:
        for start, end in (("5", "2"), ("5", "5"), ("0", "11"), ("11", "12")):
            with self.subTest(start=start, end=end), self.assertRaises(BatchJobError):
                load_batch_job(
                    self._job(self._valid(clips=[{"video": 0, "start": start, "end": end}]))
                )

    def test_unknown_source_reference_rejected(self) -> None:
        for selector in (2, "missing.mp4"):
            with self.subTest(selector=selector), self.assertRaises(BatchJobError):
                load_batch_job(
                    self._job(self._valid(clips=[{"video": selector, "start": "1", "end": "2"}]))
                )

    def test_invalid_mode_and_codec_rejected(self) -> None:
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job(self._valid(mode="turbo")))
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job(self._valid(codec="not a codec")))
        with self.assertRaises(BatchJobError):
            load_batch_job(
                self._job(self._valid(clips=[{"video": 0, "start": "1", "end": "2", "mode": "x"}]))
            )

    def test_duplicate_names_rejected(self) -> None:
        with self.assertRaises(BatchJobError):
            load_batch_job(
                self._job(
                    self._valid(
                        clips=[
                            {"video": 0, "start": "1", "end": "2", "name": "same"},
                            {"video": 1, "start": "1", "end": "2", "name": "SAME"},
                        ]
                    )
                )
            )

    def test_invalid_job_id_rejected(self) -> None:
        for bad in ("../evil", "", "a" * 65, "with space"):
            with self.subTest(value=bad), self.assertRaises(BatchJobError):
                load_batch_job(self._job(self._valid(job_id=bad)))

    def test_broken_manifest_rejected(self) -> None:
        (self.root / "empty.json").write_text('{"videos": []}', encoding="utf-8")
        with self.assertRaises(BatchJobError):
            load_batch_job(self._job({"manifest": "empty.json", "clips": [{"video": 0, "start": "0", "end": "1"}]}))

    def test_plan_lists_every_clip(self) -> None:
        job = load_batch_job(
            self._job(
                self._valid(
                    clips=[
                        {"video": 0, "start": "1", "end": "2", "name": "one"},
                        {"video": 1, "start": "3", "end": "4"},
                    ]
                )
            )
        )
        plan = format_batch_plan(job)
        self.assertIn("[0] one", plan)
        self.assertIn("[1]", plan)
        self.assertEqual(plan.count("mode="), 2)


if __name__ == "__main__":
    unittest.main()
