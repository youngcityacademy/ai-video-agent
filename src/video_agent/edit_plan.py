"""Versioned M8 edit-plan EDL: build, serialize, validate and approve.

The M3 EDL is a cut-request format tied to a media manifest, so M8 uses its
own explicitly versioned planning schema. Decisions are proposals only:
nothing is executed, and only approved decisions can change the proposed
timeline.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import TypedDict

from video_agent.cutter import unique_path
from video_agent.edit_analysis import (
    EditAnalysisError,
    TranscriptDocument,
    analyze_transcript,
    generate_decisions,
    load_transcript,
)
from video_agent.manifest import new_job_id

SCHEMA = "video_agent.edit_plan"
SCHEMA_VERSION = 1
APPROVAL_STATES = ("pending", "approved", "rejected")
CONFIDENCE_LEVELS = ("high", "medium", "low")
PAUSE_KEEP_SECONDS = 0.5


class EditPlanError(ValueError):
    """Raised when an edit plan is malformed or an approval is invalid."""


class RangeEntry(TypedDict):
    """One kept range on the proposed timeline."""

    start: float
    end: float


class ClipTimeline(TypedDict):
    """The kept ranges of one source clip."""

    clip_index: int
    ranges: list[RangeEntry]


class ApprovalResult(TypedDict):
    """Outcome of one approval or rejection update."""

    plan: str
    changed: list[str]
    state: str
    counts: dict[str, int]
    validation: str


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _decision_from_dict(document: dict) -> dict:
    required = (
        "decision_id", "decision_type", "clip_index", "start", "end",
        "segment_ids", "reason", "evidence", "confidence", "approval",
        "changes_timeline",
    )
    missing = [key for key in required if key not in document]
    if missing:
        raise EditPlanError(f"Decision is missing field(s): {', '.join(missing)}")
    if not isinstance(document["decision_id"], str) or not document["decision_id"]:
        raise EditPlanError("Decision has no decision_id.")
    if document["approval"] not in APPROVAL_STATES:
        raise EditPlanError(
            f"Decision {document['decision_id']} has invalid approval "
            f"{document['approval']!r}."
        )
    return dict(document)


def _subtract(
    ranges: list[tuple[float, float]], cut_start: float, cut_end: float
) -> list[tuple[float, float]]:
    output: list[tuple[float, float]] = []
    for begin, finish in ranges:
        if cut_end <= begin or cut_start >= finish:
            output.append((begin, finish))
            continue
        if cut_start > begin:
            output.append((begin, cut_start))
        if cut_end < finish:
            output.append((cut_end, finish))
    return output


def proposed_ranges(
    sources: list[dict], decisions: list[dict]
) -> list[ClipTimeline]:
    """Timeline remaining after only *approved* timeline-changing decisions."""

    timeline: list[ClipTimeline] = []
    for source in sources:
        clip_index = int(source["clip_index"])
        duration = float(source["duration"]) if source.get("duration") else 0.0
        ranges: list[tuple[float, float]] = [(0.0, duration)] if duration > 0 else []
        cuts = sorted(
            (float(decision["start"]), float(decision["end"]))
            for decision in decisions
            if decision["approval"] == "approved"
            and decision["changes_timeline"]
            and decision["clip_index"] == clip_index
        )
        for cut_start, cut_end in cuts:
            ranges = _subtract(ranges, cut_start, cut_end)
        timeline.append(
            {
                "clip_index": clip_index,
                "ranges": [
                    {"start": round(begin, 3), "end": round(finish, 3)}
                    for begin, finish in ranges
                    if finish - begin > 0.001
                ],
            }
        )
    return timeline


def validate_plan(
    document: dict, *, known_segment_ids: set[str] | None = None
) -> list[dict[str, object]]:
    """Return every validation check for an edit-plan document."""

    checks: list[dict[str, object]] = []

    def check(name: str, condition: bool, detail: str) -> None:
        checks.append(
            {"name": name, "status": "pass" if condition else "fail", "detail": detail}
        )

    check("schema", document.get("schema") == SCHEMA, str(document.get("schema")))
    check(
        "schema version",
        document.get("schema_version") == SCHEMA_VERSION,
        str(document.get("schema_version")),
    )
    decisions = document.get("decisions")
    check("decisions list", isinstance(decisions, list), type(decisions).__name__)
    if not isinstance(decisions, list):
        return checks

    sources = {
        int(source["clip_index"]): float(source.get("duration") or 0.0)
        for source in document.get("sources") or []
        if isinstance(source, dict) and "clip_index" in source
    }
    identifiers = [decision.get("decision_id") for decision in decisions]
    check(
        "unique decision IDs",
        len(identifiers) == len(set(identifiers)),
        f"{len(identifiers)} decisions",
    )

    bad_ranges = []
    bad_approvals = []
    bad_confidence = []
    bad_segments = []
    bad_evidence = []
    bad_timeline_effects = []
    for decision in decisions:
        decision_id = decision.get("decision_id")
        try:
            start = float(decision["start"])
            end = float(decision["end"])
        except (KeyError, TypeError, ValueError):
            bad_ranges.append(f"{decision_id}: non-numeric range")
            continue
        clip_index = decision.get("clip_index")
        clip_duration = sources.get(clip_index) if isinstance(clip_index, int) else None
        if not (0 <= start < end):
            bad_ranges.append(f"{decision_id}: {start}-{end} is empty or negative")
        elif clip_duration and end > clip_duration + 0.001:
            bad_ranges.append(f"{decision_id}: {end} exceeds clip {clip_index} ({clip_duration})")
        if decision.get("approval") not in APPROVAL_STATES:
            bad_approvals.append(str(decision_id))
        if decision.get("confidence") not in CONFIDENCE_LEVELS:
            bad_confidence.append(str(decision_id))
        segment_ids = decision.get("segment_ids") or []
        if known_segment_ids is not None and any(
            segment_id not in known_segment_ids for segment_id in segment_ids
        ):
            bad_segments.append(str(decision_id))
        if not decision.get("reason") or not decision.get("evidence"):
            bad_evidence.append(str(decision_id))
        if (
            decision.get("changes_timeline")
            and decision.get("decision_type") != "trim_pause_candidate"
        ):
            bad_timeline_effects.append(str(decision_id))

    check("decision time ranges", not bad_ranges, "; ".join(bad_ranges) or "all valid")
    check("approval states", not bad_approvals, "; ".join(bad_approvals) or "all valid")
    check("confidence labels", not bad_confidence, "; ".join(bad_confidence) or "all valid")
    check(
        "segment references",
        not bad_segments,
        "; ".join(bad_segments) or "all resolve",
    )
    check("reasons and evidence", not bad_evidence, "; ".join(bad_evidence) or "all present")
    check(
        "timeline-changing decisions",
        not bad_timeline_effects,
        "; ".join(bad_timeline_effects) or "only approved review trims can change the timeline",
    )

    timeline = proposed_ranges(document.get("sources") or [], decisions)
    outside = [
        f"clip {entry['clip_index']} range {item}"
        for entry in timeline
        for item in entry["ranges"]
        if sources.get(entry["clip_index"]) and item["end"] > sources[entry["clip_index"]] + 0.001
    ]
    check("proposed timeline bounds", not outside, "; ".join(outside) or "within source duration")
    return checks


def _validation_status(checks: list[dict[str, object]]) -> str:
    return "passed" if all(item["status"] == "pass" for item in checks) else "failed"


def build_plan(
    transcript_path: str | Path,
    *,
    gap_threshold: float = 2.0,
    created_at: str | None = None,
    job_id: str | None = None,
) -> dict[str, object]:
    """Analyze a transcript and produce the complete M8 planning EDL."""

    try:
        transcript: TranscriptDocument = load_transcript(transcript_path)
        findings, summary = analyze_transcript(transcript, gap_threshold=gap_threshold)
    except EditAnalysisError as exc:
        raise EditPlanError(str(exc)) from exc

    decisions = []
    for number, proposal in enumerate(generate_decisions(transcript, findings), start=1):
        decisions.append(
            {
                "decision_id": f"D{number:04d}",
                "decision_type": proposal.decision_type,
                "clip_index": proposal.clip_index,
                "start": round(proposal.start, 3),
                "end": round(proposal.end, 3),
                "segment_ids": list(proposal.segment_ids),
                "reason": proposal.reason,
                "evidence": list(proposal.evidence),
                "confidence": proposal.confidence,
                "approval": "pending",
                "changes_timeline": proposal.changes_timeline,
            }
        )

    sources = [
        {
            "clip_index": clip.clip_index,
            "clip_id": clip.clip_id,
            "source_path": clip.source_path,
            "duration": clip.duration,
            "status": clip.status,
        }
        for clip in transcript.clips
    ]
    document: dict[str, object] = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "milestone": "M8",
        "job_id": job_id or new_job_id(),
        "created_at": created_at or _now(),
        "transcript": {
            "path": str(transcript_path),
            "job_id": transcript.job_id,
            "source_edl": transcript.source_edl,
            "engine": transcript.engine,
        },
        "sources": sources,
        "analysis": {
            "summary": summary,
            "findings": [finding.to_dict() for finding in findings],
        },
        "decisions": decisions,
        "timeline": {
            "original": [
                {
                    "clip_index": source["clip_index"],
                    "source_path": source["source_path"],
                    "duration_seconds": source["duration"],
                }
                for source in sources
            ],
            "proposed": proposed_ranges(sources, decisions),
        },
    }
    known = {segment.segment_id for segment in transcript.segments}
    checks = validate_plan(document, known_segment_ids=known)
    document["validation"] = {"status": _validation_status(checks), "checks": checks}
    return document


def write_plan(document: dict, path: str | Path, *, overwrite: bool = False) -> Path:
    """Write the EDL as UTF-8 JSON; never overwrites unless told to."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        destination = unique_path(destination)
    with destination.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return destination


def load_plan(path: str | Path) -> dict:
    """Load and structurally validate an M8 plan document."""

    source = Path(path)
    if not source.is_file():
        raise EditPlanError(f"Plan not found: {source}")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EditPlanError(f"Plan is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise EditPlanError("Plan must contain a JSON object.")
    if document.get("schema") != SCHEMA:
        raise EditPlanError(f"Not a {SCHEMA} document: {document.get('schema')!r}")
    if document.get("schema_version") != SCHEMA_VERSION:
        raise EditPlanError(
            f"Unsupported plan version {document.get('schema_version')!r}."
        )
    if not isinstance(document.get("decisions"), list):
        raise EditPlanError("Plan has no decisions list.")
    for decision in document["decisions"]:
        if not isinstance(decision, dict):
            raise EditPlanError("Plan contains a non-object decision.")
        _decision_from_dict(decision)
    return document


def set_approvals(
    path: str | Path, decision_ids: list[str], state: str
) -> ApprovalResult:
    """Approve or reject pending decisions, updating the plan atomically."""

    if state not in ("approved", "rejected"):
        raise EditPlanError(f"Invalid approval state {state!r}.")
    plan_path = Path(path)
    document = load_plan(plan_path)
    by_id = {decision["decision_id"]: decision for decision in document["decisions"]}
    missing = [decision_id for decision_id in decision_ids if decision_id not in by_id]
    if missing:
        raise EditPlanError(f"Unknown decision ID(s): {', '.join(missing)}")
    changed = []
    for decision_id in decision_ids:
        decision = by_id[decision_id]
        if decision["approval"] != "pending":
            raise EditPlanError(
                f"Decision {decision_id} is already {decision['approval']}; "
                "only pending decisions can change."
            )
        changed.append(decision_id)
    for decision_id in changed:
        by_id[decision_id]["approval"] = state

    document["timeline"]["proposed"] = proposed_ranges(
        document.get("sources") or [], document["decisions"]
    )
    checks = validate_plan(document)
    document["validation"] = {"status": _validation_status(checks), "checks": checks}

    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", prefix=".plan-", dir=plan_path.parent,
            delete=False, encoding="utf-8",
        ) as handle:
            temporary_name = handle.name
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary_name, plan_path)
    except BaseException:
        if temporary_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary_name)
        raise
    counts = {
        state: sum(1 for decision in document["decisions"] if decision["approval"] == state)
        for state in APPROVAL_STATES
    }
    return {
        "plan": str(plan_path),
        "changed": changed,
        "state": state,
        "counts": counts,
        "validation": document["validation"]["status"],
    }


def format_plan_summary(document: dict) -> str:
    """Short summary printed after planning."""

    summary = document.get("analysis", {}).get("summary", {})
    decisions = document.get("decisions", [])
    lines = [
        f"Plan {document.get('job_id')} from {document.get('transcript', {}).get('path')}",
        f"  clips={summary.get('clips')} segments={summary.get('segments')} "
        f"findings={sum(summary.get('findings', {}).values())}",
        f"  decisions={len(decisions)} (all pending until approved)",
        f"  validation={document.get('validation', {}).get('status')}",
    ]
    return "\n".join(lines)


def format_review(document: dict) -> str:
    """Detailed, human-readable review of every decision."""

    lines = [f"Review of plan {document.get('job_id')} ({len(document['decisions'])} decisions):"]
    for decision in document["decisions"]:
        lines.append(
            f"  {decision['decision_id']} [{decision['approval']}] "
            f"{decision['decision_type']}  "
            f"{decision['start']:.3f}s - {decision['end']:.3f}s "
            f"(clip {decision['clip_index']})"
        )
        lines.append(f"      reason:     {decision['reason']}")
        lines.append(f"      confidence: {decision['confidence']}  "
                     f"changes timeline: {decision['changes_timeline']}")
        for evidence in decision["evidence"]:
            lines.append(f"      evidence:   {evidence}")
    return "\n".join(lines)
