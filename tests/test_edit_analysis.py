"""Tests for transcript normalization, analysis and decision generation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.edit_analysis import (  # noqa: E402
    EditAnalysisError,
    analyze_transcript,
    generate_decisions,
    load_transcript,
)


def _segment(index, start, end, text, **extra):
    document = {"id": index, "start": start, "end": end, "text": text}
    document.update(extra)
    return document


def _clip(index=0, segments=None, **extra):
    document = {
        "clip_id": f"clip_{index:03d}",
        "clip_index": index,
        "source_path": f"C:/media/clip_{index}.mp4",
        "duration": 10.0,
        "status": "success",
        "segments": segments if segments is not None else [
            _segment(0, 0.0, 2.0, "Welcome to the product review.", avg_logprob=-0.2, no_speech_prob=0.01),
            _segment(1, 2.2, 4.0, "The kitchen organizer is great.", avg_logprob=-0.3, no_speech_prob=0.02),
        ],
        "warnings": [],
    }
    document.update(extra)
    return document


class TranscriptLoadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write(self, document: object) -> Path:
        path = self.root / "transcript.json"
        path.write_text(
            document if isinstance(document, str) else json.dumps(document),
            encoding="utf-8",
        )
        return path

    def test_valid_transcript_preserves_fields(self) -> None:
        document = load_transcript(self._write({"job_id": "t", "clips": [_clip(warnings=["w1"])]}))
        self.assertEqual(document.job_id, "t")
        self.assertEqual(len(document.clips), 1)
        segment = document.clips[0].segments[0]
        self.assertEqual(segment.segment_id, "clip_000/s000")
        self.assertEqual(segment.avg_logprob, -0.2)
        self.assertEqual(document.clips[0].warnings, ("w1",))

    def test_empty_report_is_allowed(self) -> None:
        document = load_transcript(self._write({"clips": []}))
        self.assertEqual(document.clips, ())
        self.assertEqual(document.segments, ())

    def test_missing_file_and_malformed_json(self) -> None:
        with self.assertRaises(EditAnalysisError):
            load_transcript(self.root / "absent.json")
        with self.assertRaises(EditAnalysisError):
            load_transcript(self._write("{oops"))
        with self.assertRaises(EditAnalysisError):
            load_transcript(self._write("[]"))

    def test_missing_clips_key(self) -> None:
        with self.assertRaises(EditAnalysisError):
            load_transcript(self._write({"job_id": "t"}))

    def test_clip_without_index(self) -> None:
        with self.assertRaises(EditAnalysisError):
            load_transcript(self._write({"clips": [{"clip_id": "x", "segments": []}]}))

    def test_invalid_timestamps_are_recorded_not_invented(self) -> None:
        clip = _clip(segments=[
            _segment(0, 5.0, 1.0, "reversed"),
            _segment(1, -1.0, 2.0, "negative"),
            _segment(2, "x", 2.0, "non numeric"),
            _segment(3, 1.0, 2.0, "valid"),
        ])
        document = load_transcript(self._write({"clips": [clip]}))
        self.assertEqual(len(document.clips[0].segments), 1)
        self.assertEqual(len(document.clips[0].problems), 3)

    def test_out_of_order_segments_are_sorted_and_noted(self) -> None:
        clip = _clip(segments=[
            _segment(0, 5.0, 6.0, "later"),
            _segment(1, 1.0, 2.0, "earlier"),
        ])
        document = load_transcript(self._write({"clips": [clip]}))
        starts = [segment.start for segment in document.clips[0].segments]
        self.assertEqual(starts, [1.0, 5.0])
        self.assertTrue(any("sorted" in problem for problem in document.clips[0].problems))

    def test_missing_confidence_values_become_none(self) -> None:
        clip = _clip(segments=[_segment(0, 0.0, 1.0, "no confidence fields")])
        segment = load_transcript(self._write({"clips": [clip]})).clips[0].segments[0]
        self.assertIsNone(segment.avg_logprob)
        self.assertIsNone(segment.no_speech_prob)

    def test_end_clamped_to_clip_duration(self) -> None:
        clip = _clip(segments=[_segment(0, 1.0, 99.0, "too long")])
        document = load_transcript(self._write({"clips": [clip]}))
        self.assertEqual(document.clips[0].segments[0].end, 10.0)
        self.assertTrue(any("clamped" in problem for problem in document.clips[0].problems))


class AnalysisTests(unittest.TestCase):
    def _analyze(self, clips, **kwargs):
        with tempfile.TemporaryDirectory(prefix="video_agent_test_") as temporary:
            path = Path(temporary) / "t.json"
            path.write_text(json.dumps({"clips": clips}), encoding="utf-8")
            document = load_transcript(path)
            return document, analyze_transcript(document, **kwargs)

    def _categories(self, findings):
        return [finding.category for finding in findings]

    def test_sentence_boundaries_with_and_without_punctuation(self) -> None:
        _, (findings, _) = self._analyze([_clip(segments=[
            _segment(0, 0.0, 1.0, "A complete sentence."),
            _segment(1, 2.0, 3.0, "no punctuation here"),
            _segment(2, 3.2, 4.0, "Starts uppercase"),
        ])])
        categories = self._categories(findings)
        self.assertIn("sentence_boundary", categories)
        self.assertIn("potential_sentence_boundary", categories)
        boundary = next(f for f in findings if f.category == "sentence_boundary")
        self.assertEqual(boundary.confidence, "high")

    def test_exact_and_similar_repetition(self) -> None:
        _, (findings, _) = self._analyze([_clip(segments=[
            _segment(0, 0.0, 1.0, "Thank you very much."),
            _segment(1, 1.2, 2.2, "Thank you very much."),
            _segment(2, 2.4, 3.4, "Welcome to the product review"),
            _segment(3, 3.6, 4.2, "Welcome to the product reviews"),
            _segment(4, 4.4, 4.6, "ok"),
            _segment(5, 4.8, 5.0, "ok"),
        ])])
        categories = self._categories(findings)
        self.assertIn("repeated_content", categories)
        self.assertIn("similar_content", categories)
        exact = next(f for f in findings if f.category == "repeated_content")
        self.assertEqual(len(exact.segment_ids), 2)
        similar = next(f for f in findings if f.category == "similar_content")
        self.assertEqual(similar.confidence, "low")

    def test_speech_gaps_with_configurable_threshold(self) -> None:
        clip = _clip(segments=[
            _segment(0, 0.0, 1.0, "first"),
            _segment(1, 4.0, 5.0, "second"),
        ])
        _, (with_gap, _) = self._analyze([clip], gap_threshold=2.0)
        self.assertIn("speech_gap", self._categories(with_gap))
        _, (without_gap, _) = self._analyze([clip], gap_threshold=5.0)
        self.assertNotIn("speech_gap", self._categories(without_gap))

    def test_flagged_segments_short_segments_and_warnings(self) -> None:
        clip = _clip(
            segments=[
                _segment(0, 0.0, 2.0, "flagged text", flags=["low_confidence"]),
                _segment(1, 2.1, 2.2, "tiny"),
            ],
            warnings=["segment 1: timestamps clamped to the clip"],
        )
        _, (findings, _) = self._analyze([clip])
        categories = self._categories(findings)
        self.assertIn("flagged_segment", categories)
        self.assertIn("short_segment", categories)
        self.assertIn("transcript_warning", categories)

    def test_key_phrases_are_heuristic(self) -> None:
        _, (findings, _) = self._analyze([_clip(segments=[
            _segment(0, 0.0, 1.0, "kitchen organizer works"),
            _segment(1, 1.2, 2.2, "kitchen organizer again"),
        ])])
        phrases = [f for f in findings if f.category == "key_phrase"]
        self.assertTrue(phrases)
        self.assertIn("kitchen organizer", phrases[0].explanation)
        self.assertEqual(phrases[0].confidence, "low")
        self.assertIn("not verified meaning", phrases[0].recommended_action.lower())

    def test_analysis_is_deterministic(self) -> None:
        clip = _clip()
        _, (first, summary_first) = self._analyze([clip])
        _, (second, summary_second) = self._analyze([clip])
        self.assertEqual([f.to_dict() for f in first], [f.to_dict() for f in second])
        self.assertEqual(summary_first, summary_second)


class DecisionGenerationTests(unittest.TestCase):
    def _document(self):
        clip = _clip(
            segments=[
                _segment(0, 0.0, 2.0, "Welcome to the review."),
                _segment(1, 5.0, 7.0, "Thanks for watching."),
            ]
        )
        with tempfile.TemporaryDirectory(prefix="video_agent_test_") as temporary:
            path = Path(temporary) / "t.json"
            path.write_text(json.dumps({"clips": [clip]}), encoding="utf-8")
            return load_transcript(path)

    def test_decisions_are_proposals_only(self) -> None:
        document = self._document()
        findings, _ = analyze_transcript(document)
        decisions = generate_decisions(document, findings)
        self.assertTrue(decisions)
        types = {decision.decision_type for decision in decisions}
        self.assertIn("opening_candidate", types)
        self.assertTrue(all(decision.reason for decision in decisions))
        self.assertTrue(all(decision.evidence for decision in decisions))
        self.assertTrue(all(decision.confidence in ("high", "medium", "low") for decision in decisions))
        # Only pause trimming may change the timeline, and nothing is deleted.
        for decision in decisions:
            if decision.changes_timeline:
                self.assertEqual(decision.decision_type, "trim_pause_candidate")
            self.assertNotIn("delete", decision.decision_type)
            self.assertNotIn("remove", decision.decision_type)

    def test_gap_decision_starts_after_pause_keep(self) -> None:
        document = self._document()
        findings, _ = analyze_transcript(document)
        trims = [d for d in generate_decisions(document, findings) if d.decision_type == "trim_pause_candidate"]
        self.assertEqual(len(trims), 1)
        self.assertAlmostEqual(trims[0].start, 2.5, places=3)  # 2.0 + 0.5 kept
        self.assertAlmostEqual(trims[0].end, 5.0, places=3)

    def test_contiguous_segments_produce_non_empty_boundary_decisions(self) -> None:
        clip = _clip(segments=[
            _segment(0, 0.0, 2.0, "first part without punctuation"),
            _segment(1, 2.0, 4.0, "Second part starts uppercase"),
        ])
        with tempfile.TemporaryDirectory(prefix="video_agent_test_") as temporary:
            path = Path(temporary) / "t.json"
            path.write_text(json.dumps({"clips": [clip]}), encoding="utf-8")
            document = load_transcript(path)
        findings, _ = analyze_transcript(document)
        self.assertTrue(any(f.category == "potential_sentence_boundary" for f in findings))
        decisions = generate_decisions(document, findings)
        boundaries = [d for d in decisions if d.decision_type == "review_boundary"]
        self.assertTrue(boundaries)
        self.assertTrue(all(d.end > d.start for d in boundaries))

    def test_decision_order_is_deterministic(self) -> None:
        document = self._document()
        findings, _ = analyze_transcript(document)
        first = [(d.decision_type, d.start, d.segment_ids) for d in generate_decisions(document, findings)]
        second = [(d.decision_type, d.start, d.segment_ids) for d in generate_decisions(document, findings)]
        self.assertEqual(first, second)
        starts = [item[1] for item in first]
        self.assertEqual(starts, sorted(starts))


if __name__ == "__main__":
    unittest.main()
