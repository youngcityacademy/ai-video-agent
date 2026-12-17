"""Tests for the M8 plan EDL, validation, approval and CLI."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.edit_plan import (  # noqa: E402
    EditPlanError,
    build_plan,
    format_review,
    load_plan,
    proposed_ranges,
    set_approvals,
    validate_plan,
    write_plan,
)
from video_agent.main import main as cli_main  # noqa: E402


def _fixture(root: Path) -> Path:
    transcript = {
        "schema_version": 1,
        "job_id": "t-job",
        "source_edl": "C:/x/edl.json",
        "engine": {"name": "faster-whisper", "vad": {"enabled": True}},
        "clips": [
            {
                "clip_id": "clip_000",
                "clip_index": 0,
                "source_path": str(root / "source.mp4"),
                "duration": 10.0,
                "status": "success",
                "warnings": [],
                "segments": [
                    {"id": 0, "start": 0.0, "end": 2.0, "text": "Welcome to the product review.", "avg_logprob": -0.2, "no_speech_prob": 0.01, "flags": []},
                    {"id": 1, "start": 6.0, "end": 8.0, "text": "The kitchen organizer is great.", "avg_logprob": -0.9, "no_speech_prob": 0.1, "flags": ["low_confidence"]},
                    {"id": 2, "start": 8.2, "end": 9.9, "text": "Thanks for watching.", "avg_logprob": -0.2, "no_speech_prob": 0.01, "flags": []},
                ],
            }
        ],
    }
    path = root / "transcript.json"
    path.write_text(json.dumps(transcript), encoding="utf-8")
    return path


class PlanBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.transcript = _fixture(self.root)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_schema_and_defaults(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        self.assertEqual(plan["schema"], "video_agent.edit_plan")
        self.assertEqual(plan["schema_version"], 1)
        self.assertEqual(plan["milestone"], "M8")
        self.assertEqual(plan["job_id"], "fixed")
        decisions = plan["decisions"]
        self.assertTrue(decisions)
        self.assertEqual([d["decision_id"] for d in decisions],
                         [f"D{i:04d}" for i in range(1, len(decisions) + 1)])
        self.assertTrue(all(d["approval"] == "pending" for d in decisions))
        self.assertEqual(plan["validation"]["status"], "passed")

    def test_decision_ranges_and_references_are_valid(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        segments = {
            f"clip_000/s{i:03d}" for i in range(3)
        }
        for decision in plan["decisions"]:
            self.assertLess(decision["start"], decision["end"])
            self.assertGreaterEqual(decision["start"], 0)
            self.assertLessEqual(decision["end"], 10.0 + 0.001)
            self.assertTrue(decision["reason"])
            self.assertTrue(decision["evidence"])
            self.assertTrue(set(decision["segment_ids"]) <= segments)

    def test_timeline_changing_decisions_are_trim_only(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        for decision in plan["decisions"]:
            if decision["changes_timeline"]:
                self.assertEqual(decision["decision_type"], "trim_pause_candidate")
            self.assertNotIn("delete", decision["decision_type"])
            self.assertNotIn("remove", decision["decision_type"])

    def test_contiguous_boundary_decisions_pass_validation(self) -> None:
        transcript = {
            "clips": [
                {
                    "clip_id": "clip_000", "clip_index": 0,
                    "source_path": str(self.root / "source.mp4"), "duration": 10.0,
                    "segments": [
                        {"id": 0, "start": 0.0, "end": 2.0, "text": "no punctuation here"},
                        {"id": 1, "start": 2.0, "end": 4.0, "text": "Next one starts uppercase"},
                    ],
                }
            ]
        }
        path = self.root / "contiguous.json"
        path.write_text(json.dumps(transcript), encoding="utf-8")
        plan = build_plan(path, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        self.assertEqual(plan["validation"]["status"], "passed")
        boundary = [
            decision for decision in plan["decisions"]
            if decision["decision_type"] == "review_boundary"
        ]
        self.assertTrue(boundary)
        self.assertTrue(all(d["end"] > d["start"] for d in boundary))

    def test_output_is_deterministic(self) -> None:
        first = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        second = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        self.assertEqual(
            json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True)
        )

    def test_invalid_decision_range_fails_validation(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        plan["decisions"][0]["end"] = 999.0
        checks = {check["name"]: check for check in validate_plan(plan)}
        self.assertEqual(checks["decision time ranges"]["status"], "fail")

    def test_missing_source_reference_fails_validation(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        plan["decisions"][0]["segment_ids"] = ["nope/s999"]
        checks = {
            check["name"]: check
            for check in validate_plan(plan, known_segment_ids={"clip_000/s000"})
        }
        self.assertEqual(checks["segment references"]["status"], "fail")

    def test_write_never_overwrites(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        first = write_plan(plan, self.root / "plans" / "p.json")
        original = first.read_bytes()
        second = write_plan(plan, self.root / "plans" / "p.json")
        self.assertNotEqual(first, second)
        self.assertTrue(second.name.startswith("p_"))
        self.assertEqual(first.read_bytes(), original)

    def test_round_trip(self) -> None:
        plan = build_plan(self.transcript, created_at="2026-01-01T00:00:00+00:00", job_id="fixed")
        path = write_plan(plan, self.root / "plans" / "p.json")
        self.assertEqual(load_plan(path), plan)

    def test_load_rejects_non_plans(self) -> None:
        bad = self.root / "bad.json"
        bad.write_text("{}", encoding="utf-8")
        with self.assertRaises(EditPlanError):
            load_plan(bad)
        wrong_version = dict(load_plan(write_plan(
            build_plan(self.transcript, created_at="x", job_id="y"), self.root / "v.json"
        )))
        wrong_version["schema_version"] = 99
        bad.write_text(json.dumps(wrong_version), encoding="utf-8")
        with self.assertRaises(EditPlanError):
            load_plan(bad)


class ApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        plan = build_plan(
            _fixture(self.root), created_at="2026-01-01T00:00:00+00:00", job_id="fixed"
        )
        self.path = write_plan(plan, self.root / "plan.json")
        self.plan = load_plan(self.path)
        self.trim = next(
            decision["decision_id"]
            for decision in self.plan["decisions"]
            if decision["changes_timeline"]
        )
        self.other = next(
            decision["decision_id"]
            for decision in self.plan["decisions"]
            if not decision["changes_timeline"]
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_approve_and_reject(self) -> None:
        result = set_approvals(self.path, [self.trim], "approved")
        self.assertEqual(result["changed"], [self.trim])
        self.assertEqual(result["counts"]["approved"], 1)
        result = set_approvals(self.path, [self.other], "rejected")
        self.assertEqual(result["counts"]["rejected"], 1)
        updated = load_plan(self.path)
        states = {d["decision_id"]: d["approval"] for d in updated["decisions"]}
        self.assertEqual(states[self.trim], "approved")
        self.assertEqual(states[self.other], "rejected")

    def test_unknown_id_rejected(self) -> None:
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, ["D9999"], "approved")

    def test_invalid_state_rejected(self) -> None:
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, [self.trim], "pending")
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, [self.trim], "reset")

    def test_state_transitions_are_explicit(self) -> None:
        set_approvals(self.path, [self.trim], "approved")
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, [self.trim], "approved")
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, [self.trim], "rejected")

    def test_rejected_cannot_be_approved(self) -> None:
        set_approvals(self.path, [self.other], "rejected")
        with self.assertRaises(EditPlanError):
            set_approvals(self.path, [self.other], "approved")

    def test_only_approved_decisions_change_the_proposed_timeline(self) -> None:
        def ranges(document):
            return next(
                entry["ranges"]
                for entry in document["timeline"]["proposed"]
                if entry["clip_index"] == 0
            )

        self.assertEqual(ranges(self.plan), [{"start": 0.0, "end": 10.0}])
        set_approvals(self.path, [self.trim], "rejected")
        self.assertEqual(ranges(load_plan(self.path)), [{"start": 0.0, "end": 10.0}])
        other_trim = [
            decision["decision_id"]
            for decision in load_plan(self.path)["decisions"]
            if decision["changes_timeline"] and decision["approval"] == "pending"
        ]
        if other_trim:
            set_approvals(self.path, other_trim[:1], "approved")
            trimmed = ranges(load_plan(self.path))
            self.assertNotEqual(trimmed, [{"start": 0.0, "end": 10.0}])

    def test_proposed_ranges_ignore_pending_and_rejected(self) -> None:
        sources = [{"clip_index": 0, "duration": 10.0}]
        decisions = [
            {"decision_id": "D1", "clip_index": 0, "start": 2.5, "end": 6.0,
             "approval": "pending", "changes_timeline": True},
            {"decision_id": "D2", "clip_index": 0, "start": 7.0, "end": 8.0,
             "approval": "rejected", "changes_timeline": True},
        ]
        self.assertEqual(
            proposed_ranges(sources, decisions),
            [{"clip_index": 0, "ranges": [{"start": 0.0, "end": 10.0}]}],
        )
        decisions[0]["approval"] = "approved"
        self.assertEqual(
            proposed_ranges(sources, decisions),
            [{"clip_index": 0, "ranges": [
                {"start": 0.0, "end": 2.5}, {"start": 6.0, "end": 10.0},
            ]}],
        )

    def test_review_text_shows_decisions(self) -> None:
        text = format_review(self.plan)
        self.assertIn(self.trim, text)
        self.assertIn("reason:", text)
        self.assertIn("evidence:", text)
        self.assertIn("confidence:", text)


class PlanCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        self.root = Path(self._temporary.name)
        self.transcript = _fixture(self.root)
        self.output = self.root / "m8"

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_plan_create_review_approve_reject(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli_main(["plan", str(self.transcript), "--output-dir", str(self.output)])
        self.assertEqual(code, 0)
        plan_files = list((self.output / "plans").glob("*.plan.json"))
        self.assertEqual(len(plan_files), 1)
        plan_path = plan_files[0]

        with contextlib.redirect_stdout(io.StringIO()) as review:
            self.assertEqual(cli_main(["plan", "--review", str(plan_path)]), 0)
        self.assertIn("Review of plan", review.getvalue())

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli_main(["plan", "--approve", "D0001", "--plan", str(plan_path)]), 0
            )
            self.assertEqual(
                cli_main(["plan", "--reject", "D0002", "--plan", str(plan_path)]), 0
            )
        document = load_plan(plan_path)
        states = {d["decision_id"]: d["approval"] for d in document["decisions"]}
        self.assertEqual(states["D0001"], "approved")
        self.assertEqual(states["D0002"], "rejected")

    def test_cli_errors(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main(["plan"]), 2)
            self.assertEqual(
                cli_main(["plan", "--approve", "D0001", "--plan", "C:/missing.json"]), 2
            )
            self.assertEqual(cli_main(["plan", "--review", "C:/missing.json"]), 2)
            self.assertEqual(
                cli_main(["plan", "--approve", "D0001"]), 2
            )
        with contextlib.redirect_stdout(io.StringIO()):
            cli_main(["plan", str(self.transcript), "--output-dir", str(self.output)])
        plan_path = next((self.output / "plans").glob("*.plan.json"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                cli_main(["plan", "--approve", "D9999", "--plan", str(plan_path)]), 2
            )
            self.assertEqual(
                cli_main(["plan", "--approve", "D0001", "--reject", "D0002", "--plan", str(plan_path)]), 2
            )


if __name__ == "__main__":
    unittest.main()
