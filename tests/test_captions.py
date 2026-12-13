"""Tests for timeline mapping and SRT/WebVTT rendering."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.captions import (  # noqa: E402
    CaptionError,
    TimelineCue,
    build_caption_report,
    load_assembly_timings,
    load_transcript,
    map_transcript,
    refine_cues,
    render_srt,
    render_vtt,
    validate_cues,
)


def _segment(start: float, end: float, text: str = "hello") -> dict:
    return {"id": 0, "start": start, "end": end, "text": text}


def _clip(clip_index: int, segments: list[dict], status: str = "success", error=None) -> dict:
    return {
        "clip_id": f"clip_{clip_index:03d}",
        "clip_index": clip_index,
        "status": status,
        "error": error,
        "segments": segments,
    }


def _transcript(*clips: dict) -> dict:
    return {"schema_version": 1, "job_id": "job-1", "clips": list(clips)}


class AssemblyTimingTests(unittest.TestCase):
    def _write(self, document: object) -> Path:
        temporary = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        temporary.write(json.dumps(document))
        temporary.close()
        self.addCleanup(Path(temporary.name).unlink)
        return Path(temporary.name)

    def _report(self, clips: list[dict], final: float | None = 9.0) -> Path:
        return self._write(
            {
                "milestone": "M4",
                "clips": clips,
                "final_output": {"duration_seconds": final} if final else None,
            }
        )

    def test_offsets_follow_position_order(self) -> None:
        report = self._report(
            [
                {"position": 1, "clip_index": 7, "normalized_duration_seconds": 3.0},
                {"position": 0, "clip_index": 2, "normalized_duration_seconds": 2.0},
            ],
            final=5.0,
        )
        timings, final = load_assembly_timings(report)
        self.assertEqual(final, 5.0)
        self.assertEqual([(t.clip_index, t.offset, t.duration) for t in timings],
                         [(2, 0.0, 2.0), (7, 2.0, 3.0)])

    def test_invalid_reports_rejected(self) -> None:
        cases = [
            {"clips": []},
            {"clips": [{"position": 0, "clip_index": 0, "normalized_duration_seconds": 0}]},
            {"clips": [{"position": 0, "clip_index": 0}]},
            {"clips": [
                {"position": 0, "clip_index": 0, "normalized_duration_seconds": 1},
                {"position": 0, "clip_index": 1, "normalized_duration_seconds": 1},
            ]},
            {"clips": [
                {"position": 0, "clip_index": 0, "normalized_duration_seconds": 1},
                {"position": 1, "clip_index": 0, "normalized_duration_seconds": 1},
            ]},
        ]
        for document in cases:
            with self.subTest(document=document), self.assertRaises(CaptionError):
                load_assembly_timings(self._write(document))

    def test_missing_and_invalid_json_rejected(self) -> None:
        with self.assertRaises(CaptionError):
            load_assembly_timings("C:/definitely/not/here.json")
        broken = self._write("ignored")
        broken.write_text("{oops", encoding="utf-8")
        with self.assertRaises(CaptionError):
            load_assembly_timings(broken)
        with self.assertRaises(CaptionError):
            load_transcript(broken)


class MappingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.timings = [
            _timing(0, 0, 2.0, offset=0.0),
            _timing(1, 1, 3.0, offset=2.0),
        ]

    def test_clip_relative_times_become_timeline_times(self) -> None:
        cues, dropped = map_transcript(
            _transcript(_clip(1, [_segment(1.0, 2.0, "second clip")])), self.timings
        )
        self.assertEqual(dropped, [])
        self.assertEqual((cues[0].start, cues[0].end), (3.0, 4.0))

    def test_trimming_clamps_to_clip_end(self) -> None:
        cues, _ = map_transcript(
            _transcript(_clip(0, [_segment(1.5, 5.0)])), self.timings
        )
        self.assertEqual((cues[0].start, cues[0].end), (1.5, 2.0))

    def test_final_duration_clamps_and_drops(self) -> None:
        cues, dropped = map_transcript(
            _transcript(
                _clip(1, [_segment(0.2, 1.0, "kept"), _segment(2.5, 2.9, "past end")])
            ),
            self.timings,
            final_duration=4.0,
        )
        self.assertEqual(len(cues), 1)
        self.assertEqual((cues[0].start, cues[0].end), (2.2, 3.0))
        self.assertEqual(len(dropped), 1)

    def test_negative_timestamps_are_clamped(self) -> None:
        cues, _ = map_transcript(
            _transcript(_clip(0, [_segment(-1.0, 0.5)])), self.timings
        )
        self.assertEqual((cues[0].start, cues[0].end), (0.0, 0.5))

    def test_failed_and_unknown_clips_are_dropped_with_reasons(self) -> None:
        cues, dropped = map_transcript(
            _transcript(
                _clip(0, [_segment(0.1, 0.5)]),
                _clip(1, [], status="failed", error="engine boom"),
                _clip(9, [_segment(0.1, 0.5)]),
            ),
            self.timings,
        )
        self.assertEqual(len(cues), 1)
        self.assertEqual(len(dropped), 2)
        self.assertIn("engine boom", str(dropped[0]["reason"]))
        self.assertIn("assembly report", str(dropped[1]["reason"]))

    def test_cues_are_sorted_and_reindexed(self) -> None:
        cues, _ = map_transcript(
            _transcript(
                _clip(1, [_segment(0.5, 1.0, "b")]),
                _clip(0, [_segment(1.0, 1.5, "a")]),
            ),
            self.timings,
        )
        self.assertEqual([cue.text for cue in cues], ["a", "b"])
        self.assertEqual([cue.index for cue in cues], [1, 2])
        self.assertEqual(cues[0].start, 1.0)
        self.assertEqual(cues[1].start, 2.5)


def _timing(position: int, clip_index: int, duration: float, offset: float):
    from video_agent.captions import ClipTiming

    return ClipTiming(position=position, clip_index=clip_index, offset=offset, duration=duration)


class RefinementTests(unittest.TestCase):
    def test_long_text_is_split_within_the_original_span(self) -> None:
        text = ("word " * 40).strip()  # ~200 chars
        cues = [TimelineCue(1, 2.0, 8.0, text, 0)]
        refined, adjustments = refine_cues(cues, final_duration=8.0)
        self.assertGreater(len(refined), 1)
        self.assertEqual(refined[0].start, 2.0)
        self.assertAlmostEqual(refined[-1].end, 8.0, places=3)
        for cue in refined:
            lines = cue.text.splitlines()
            self.assertLessEqual(len(lines), 2)
            self.assertTrue(all(len(line) <= 42 for line in lines))
            self.assertGreater(cue.end, cue.start)
        self.assertIn("split", [entry["action"] for entry in adjustments])

    def test_short_cue_is_extended_into_silence(self) -> None:
        refined, adjustments = refine_cues([TimelineCue(1, 1.0, 1.2, "hi", 0)])
        self.assertAlmostEqual(refined[0].end, 2.0, places=3)
        self.assertEqual(adjustments[0]["action"], "extended")

    def test_extension_respects_next_cue_and_final_duration(self) -> None:
        cues = [
            TimelineCue(1, 0.0, 0.2, "a", 0),
            TimelineCue(2, 0.4, 0.8, "b", 0),
        ]
        refined, _ = refine_cues(cues, final_duration=0.9)
        self.assertLessEqual(refined[0].end, 0.351)
        self.assertAlmostEqual(refined[1].end, 0.9, places=3)

    def test_overlap_is_trimmed_and_tiny_cue_dropped(self) -> None:
        cues = [
            TimelineCue(1, 0.0, 2.0, "first", 0),
            TimelineCue(2, 1.5, 3.0, "second", 0),
            TimelineCue(3, 1.9, 2.0, "tiny", 0),
        ]
        refined, adjustments = refine_cues(cues)
        self.assertEqual(refined[0].end, 2.0)
        self.assertGreaterEqual(refined[1].start, 2.0)
        actions = [entry["action"] for entry in adjustments]
        self.assertIn("trimmed", actions)
        self.assertIn("dropped", actions)
        self.assertTrue(all(cue.end > cue.start for cue in refined))

    def test_text_is_wrapped_without_splitting(self) -> None:
        cue = TimelineCue(1, 0.0, 3.0, "alpha " * 12, 0)  # 72 chars, fits one cue
        refined, adjustments = refine_cues([cue])
        self.assertEqual(len(refined), 1)
        self.assertEqual(len(refined[0].text.splitlines()), 2)
        self.assertEqual(adjustments[0]["action"], "wrapped")

    def test_srt_and_vtt_are_consistent(self) -> None:
        cues = [TimelineCue(1, 0.0, 1.0, "same text", 0)]
        srt = render_srt(cues)
        vtt = render_vtt(cues)
        self.assertIn("00:00:00,000 --> 00:00:01,000", srt)
        self.assertIn("00:00:00.000 --> 00:00:01.000", vtt)
        for text in ("same text",):
            self.assertIn(text, srt)
            self.assertIn(text, vtt)

    def test_adjustments_are_recorded_in_the_report(self) -> None:
        report = build_caption_report(
            transcript_path="t.json",
            assembly_report_path="r.json",
            cues=[TimelineCue(1, 0.0, 1.0, "x", 0)],
            dropped=[],
            warnings=[],
            final_duration=1.0,
            srt_path=None,
            vtt_path=None,
            adjustments=[{"action": "split", "reason": "test", "before": {}, "after": {}}],
        )
        self.assertEqual(report["summary"]["adjustments"], 1)
        self.assertEqual(report["adjustments"][0]["action"], "split")


class RenderTests(unittest.TestCase):
    def _cues(self) -> list[TimelineCue]:
        return [
            TimelineCue(index=1, start=1.2, end=3.45, text="first line", clip_index=0),
            TimelineCue(index=2, start=3661.5, end=3662.0, text="two\nlines", clip_index=1),
        ]

    def test_srt_format(self) -> None:
        text = render_srt(self._cues())
        self.assertTrue(text.startswith("1\n"))
        self.assertIn("00:00:01,200 --> 00:00:03,450", text)
        self.assertIn("01:01:01,500 --> 01:01:02,000", text)
        self.assertIn("two\nlines", text)
        self.assertTrue(text.endswith("\n"))

    def test_vtt_format(self) -> None:
        text = render_vtt(self._cues())
        self.assertTrue(text.startswith("WEBVTT"))
        self.assertIn("00:00:01.200 --> 00:00:03.450", text)
        self.assertIn("01:01:01.500 --> 01:01:02.000", text)
        self.assertNotIn(",", text.split("WEBVTT")[1])

    def test_validation_warnings(self) -> None:
        cues = [
            TimelineCue(index=1, start=0.0, end=5.0, text="a", clip_index=0),
            TimelineCue(index=2, start=4.0, end=6.0, text="b", clip_index=0),
        ]
        warnings = validate_cues(cues, final_duration=5.5)
        self.assertTrue(any("overlaps" in w for w in warnings))
        self.assertTrue(any("past the final duration" in w for w in warnings))

    def test_cli_writes_srt_vtt_and_report(self) -> None:
        from video_agent.main import main as cli_main

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            transcript = root / "transcript.json"
            transcript.write_text(
                json.dumps(_transcript(_clip(0, [_segment(0.5, 1.5, "hello world")]))),
                encoding="utf-8",
            )
            assembly = root / "assembly.json"
            assembly.write_text(
                json.dumps(
                    {
                        "clips": [
                            {"position": 0, "clip_index": 0, "normalized_duration_seconds": 2.0}
                        ],
                        "final_output": {"duration_seconds": 2.0},
                    }
                ),
                encoding="utf-8",
            )
            output = root / "m5b"
            code = cli_main(
                [
                    "caption", str(transcript),
                    "--assembly-report", str(assembly),
                    "--output-dir", str(output),
                ]
            )
            self.assertEqual(code, 0)
            srt = list((output / "captions").glob("*.srt"))
            vtt = list((output / "captions").glob("*.vtt"))
            reports = list((output / "reports").glob("*.json"))
            self.assertEqual((len(srt), len(vtt), len(reports)), (1, 1, 1))
            self.assertIn("hello world", srt[0].read_text(encoding="utf-8"))
            self.assertIn("-->", vtt[0].read_text(encoding="utf-8"))

    def test_caption_report_fields(self) -> None:
        report = build_caption_report(
            transcript_path="t.json",
            assembly_report_path="r.json",
            cues=self._cues(),
            dropped=[{"clip_id": "clip_009", "reason": "missing"}],
            warnings=["w"],
            final_duration=3662.0,
            srt_path="a.srt",
            vtt_path="a.vtt",
        )
        self.assertEqual(report["summary"]["cues"], 2)
        self.assertEqual(report["summary"]["dropped"], 1)
        self.assertEqual(report["outputs"]["srt"], "a.srt")
        self.assertEqual(len(report["cues"]), 2)


if __name__ == "__main__":
    unittest.main()
