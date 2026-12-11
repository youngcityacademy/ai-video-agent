"""Read and validate an M3 combined EDL into an ordered assembly plan.

Pure logic only - no FFmpeg calls, no file writes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class AssemblyError(ValueError):
    """Raised when an EDL cannot be assembled safely."""


@dataclass(frozen=True)
class PlannedClip:
    """One successful M3 clip, in final assembly order."""

    position: int
    clip_index: int
    name: str | None
    path: Path
    m3_duration: float | None


@dataclass(frozen=True)
class SkippedClip:
    """A failed M3 entry that was left out of the assembly."""

    clip_index: int
    error: str | None


@dataclass(frozen=True)
class AssemblyPlan:
    """Ordered, validated input for the assembler."""

    edl_path: Path
    edl_job_id: str | None
    clips: tuple[PlannedClip, ...]
    skipped: tuple[SkippedClip, ...]


def load_edl(path: str | Path, *, strict: bool = False) -> AssemblyPlan:
    """Load an M3 EDL, preserving clip order and never dropping successes."""

    edl_path = Path(path).expanduser().resolve()
    if not edl_path.is_file():
        raise AssemblyError(f"EDL not found: {edl_path}")
    try:
        document = json.loads(edl_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AssemblyError(f"EDL is not readable JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise AssemblyError("EDL must contain a JSON object.")
    if document.get("milestone") not in (None, "M3"):
        raise AssemblyError(
            f"EDL milestone is {document.get('milestone')!r}; expected an M3 EDL."
        )
    entries = document.get("clips")
    if not isinstance(entries, list):
        raise AssemblyError("EDL has no 'clips' list.")

    planned: list[PlannedClip] = []
    skipped: list[SkippedClip] = []
    seen_indexes: set[int] = set()

    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise AssemblyError(f"EDL clips[{position}] is not an object.")
        clip_index = entry.get("clip_index")
        if not isinstance(clip_index, int) or clip_index < 0:
            raise AssemblyError(f"EDL clips[{position}] has no valid clip_index.")
        if clip_index in seen_indexes:
            raise AssemblyError(f"EDL contains duplicate clip_index {clip_index}.")
        seen_indexes.add(clip_index)
        status = entry.get("status")
        if status not in ("success", "failed"):
            raise AssemblyError(
                f"EDL clip {clip_index} has unknown status {status!r}."
            )
        if status == "failed":
            skipped.append(
                SkippedClip(clip_index=clip_index, error=entry.get("error"))
            )
            if strict:
                raise AssemblyError(
                    f"--strict: M3 clip {clip_index} failed: {entry.get('error')}"
                )
            continue
        output = entry.get("output_path")
        if not isinstance(output, str) or not output:
            raise AssemblyError(f"EDL clip {clip_index} succeeded but has no output_path.")
        clip_path = Path(output)
        if not clip_path.is_file():
            raise AssemblyError(
                f"EDL clip {clip_index} succeeded but its file is missing: {clip_path}"
            )
        name = entry.get("clip_name")
        planned.append(
            PlannedClip(
                position=0,  # assigned after ordering
                clip_index=clip_index,
                name=name if isinstance(name, str) and name else None,
                path=clip_path,
                m3_duration=entry.get("output_duration_seconds"),
            )
        )

    planned.sort(key=lambda clip: clip.clip_index)
    if not planned:
        raise AssemblyError("EDL has no successful clips to assemble.")
    ordered = tuple(
        PlannedClip(
            position=position,
            clip_index=clip.clip_index,
            name=clip.name,
            path=clip.path,
            m3_duration=clip.m3_duration,
        )
        for position, clip in enumerate(planned)
    )
    return AssemblyPlan(
        edl_path=edl_path,
        edl_job_id=document.get("job_id"),
        clips=ordered,
        skipped=tuple(skipped),
    )


def format_plan(plan: AssemblyPlan) -> str:
    """Human-readable assembly plan (used by --dry-run)."""

    lines = [
        f"Assembly plan from {plan.edl_path.name} (M3 job: {plan.edl_job_id or 'unknown'})",
        f"  clips to assemble ({len(plan.clips)}), in order:",
    ]
    for clip in plan.clips:
        label = clip.name or clip.path.stem
        lines.append(f"    [{clip.position}] {label}  <-  {clip.path}")
    if plan.skipped:
        lines.append(f"  skipped failed M3 clips ({len(plan.skipped)}):")
        for skipped in plan.skipped:
            lines.append(
                f"    clip {skipped.clip_index}: {skipped.error or 'failed in M3'}"
            )
    return "\n".join(lines)
