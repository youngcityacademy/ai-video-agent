# M8 Engineering Report - Transcript-Driven Edit Planning

## Architecture

M8 adds a planning subsystem that reads an M5 transcript report and produces a
reviewable, versioned **edit-plan EDL** before anything is cut. It follows the
project's flat-module convention instead of a new package:

```
src/video_agent/
├── edit_analysis.py   transcript loading/normalization, deterministic analysis,
│                      finding generation, decision proposals
├── edit_plan.py       versioned EDL schema, validation, serialization,
│                      approval state machine, review formatting
└── main.py            new `plan` subcommand (create / --review / --approve / --reject)
```

Data flow:

```
M5 transcript JSON
   → load + normalize segments (stable IDs: <clip_id>/s<NNN>)
   → analysis findings (sentence boundaries, repetition, gaps, flags, key phrases)
   → proposed decisions (D0001..., all pending)
   → validation → M8 plan EDL (output/m8/plans/<job>.plan.json)
   → explicit approval/rejection updates the EDL atomically
```

No model is loaded, no footage is touched, and nothing is executed.

## New files

- `src/video_agent/edit_analysis.py`
- `src/video_agent/edit_plan.py`
- `tests/test_edit_analysis.py`
- `tests/test_edit_plan.py`
- `docs/agent/M8_ENGINEERING_REPORT.md` (this file)

## Modified files

- `src/video_agent/main.py` (adds only the `plan` subcommand)
- `docs/PROGRESS.md`

## CLI usage

```powershell
$env:PYTHONPATH = "src"

# create a plan from a transcript
python -m video_agent.main plan output\m5b\transcripts\<job>.json
python -m video_agent.main plan <transcript>.json --gap-threshold 1.5 --output-dir output\m8

# inspect it
python -m video_agent.main plan --review output\m8\plans\<job>.plan.json

# explicit approvals (only pending decisions can change)
python -m video_agent.main plan --approve D0001 D0004 --plan output\m8\plans\<job>.plan.json
python -m video_agent.main plan --reject D0002 --plan output\m8\plans\<job>.plan.json
```

Exit codes: `0` success, `2` invalid input/plan or invalid approval.

## EDL schema (abridged real output)

```json
{
  "schema": "video_agent.edit_plan",
  "schema_version": 1,
  "milestone": "M8",
  "job_id": "20261216-230606-161c37",
  "created_at": "2026-12-16T23:06:06+03:00",
  "transcript": {"path": "...", "job_id": "...", "source_edl": "...", "engine": {...}},
  "sources": [{"clip_index": 0, "clip_id": "clip_000", "source_path": "...", "duration": 8.034, "status": "success"}],
  "analysis": {"summary": {"clips": 3, "segments": 10, "findings": {...}}, "findings": [...]},
  "decisions": [
    {
      "decision_id": "D0007", "decision_type": "split_point", "clip_index": 1,
      "start": 1.17, "end": 7.17, "segment_ids": ["clip_001/s000"],
      "reason": "Segment ends with sentence punctuation.",
      "evidence": ["clip_001/s000: 'Are you hiring? ...'"],
      "confidence": "high", "approval": "pending", "changes_timeline": false
    }
  ],
  "timeline": {"original": [...], "proposed": [...]},
  "validation": {"status": "passed", "checks": [{"name": "...", "status": "pass", "detail": "..."}]}
}
```

## Analysis algorithms (all deterministic, no LLM)

- **Sentence boundaries:** segment-ending punctuation = high confidence;
  missing punctuation is only a *potential* boundary (low confidence) when a
  gap >= 0.4 s or the next text starts uppercase.
- **Repeated content:** exact normalized repeats are grouped (medium);
  near-duplicates use `difflib` ratio >= 0.9 with >= 4 words (low, "may be
  coincidental"). Repetition is never classified as unnecessary.
- **Speech gaps:** consecutive segments separated by >= `--gap-threshold`
  seconds (default 2.0) are flagged for review.
- **Flagged segments:** engine flags, unusually short segments, transcript
  warnings and normalization problems are all propagated.
- **Key phrases:** frequent non-stopword bigrams, explicitly labelled
  "heuristic keyword only - not verified meaning" (low confidence).

## Decision generation

Each decision has a stable sequential ID (`D0001...`) assigned after sorting
by start, end, type and segment IDs, plus type, clip, timestamps, segment
references, reason, evidence, confidence, approval state and whether it can
change the timeline. Only `trim_pause_candidate` (from a long pause) can change
the timeline; every other decision is informational. All decisions start
`pending`.

## Approval workflow and state machine

- Allowed transitions: `pending → approved`, `pending → rejected`.
- Anything else (approve a rejected decision, re-approve an approved one,
  unknown IDs, invalid states) fails with a clear message and exit code 2.
- The proposed timeline is recomputed using **only approved**
  timeline-changing decisions; pending and rejected decisions can never
  affect it.
- Approval updates are written atomically (temp file + `os.replace`) to the
  plan file, which is an intentional review-document exception to the
  "never overwrite outputs" rule. Plan creation itself never overwrites
  (numbered variants are used).

## Safety guarantees

- Original footage is never opened for writing.
- No cuts execute automatically; M8 has no execution adapter (see below).
- No speech is dropped from the analysis: invalid or empty segments are
  reported as findings, not silently discarded.
- No timestamps are invented - invalid ones are reported and excluded.
- Validation runs on every build and every approval update.

## Execution boundary (limitation)

M8 does **not** execute edits. The existing M3/M4 infrastructure cuts from
M1 manifests and assembles M3 EDLs; wiring approved M8 decisions into it
safely would need a new manifest-driven execution adapter and is left for a
later milestone. Approved decisions are recorded and reflected in the
proposed timeline only. This is the documented limitation allowed by the M8
directive.

## Test results

`python -m unittest discover -s tests` (project venv):

- M8: **37 tests** - all passed (transcript loading/normalization edge cases,
  analysis categories, decision determinism, schema/defaults, validation,
  approval transitions, timeline effects, CLI create/review/approve/reject).
- Total: **218 tests, 0 failures, 0 errors, 1 skipped** (the M5b opt-in
  real-model test).

## Performance (measured, this laptop)

- Plan creation from the real M7 transcript (3 clips, 10 segments,
  12 findings, 13 decisions): **0.79 s**.
- Review/approval: well under 1 s each.
- Peak memory: small (JSON only); not re-instrumented, no model is loaded.

## Real-footage validation

- `Videos\Dropshipping\Day-1` is **still unavailable** (checked 2026-12-16).
- Used the existing M7 transcript produced from the documented substitute
  product footage (no new transcription was needed).
- All **11 segment references across 13 decisions** verified against the
  actual transcript segments: 0 problems.
- Controlled approval test: approved `D0001`, rejected `D0002`; approving the
  rejected `D0002` was refused (exit 2); the proposed timeline stayed
  unchanged because no timeline-trim decision was approved.
- Source footage SHA-256 hashes unchanged.
- Perceptual editing quality is **not** claimed - the resulting media was
  not watched or listened to.

## Known limitations

- Heuristic analysis only: no semantic understanding, English-oriented
  stopwords, O(n²) near-duplicate comparison (fine for short transcripts).
- No execution adapter; no CapCut/timeline export.
- No long pause exists in the M7 transcript, so the trim path was only
  exercised by automated tests.
- Approval updates are in place by design.

## Future improvements

1. Execution adapter: cut/assemble only approved decisions via M2-M4 code.
2. FCPXML/CapCut draft export of the approved timeline.
3. Sentence-level grouping and per-sentence decisions.
4. Optional LLM-assisted analysis through FCC (clearly marked as such).
