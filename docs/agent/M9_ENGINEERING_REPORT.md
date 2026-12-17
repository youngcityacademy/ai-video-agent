# M9 Engineering Report - Visual Scene Understanding

## 1. Starting commit

`eac81dc` (M8: implement transcript-driven edit planning), branch `master`,
clean working tree, 218 existing tests passing.

## 2. Ending commit

The M9 commit containing this report - see `git log` (`M9: implement visual scene understanding`).

## 3. Files created

- `src/video_agent/visual_analysis.py`
- `src/video_agent/visual_report.py`
- `src/video_agent/visual_integration.py`
- `tests/test_visual_analysis.py`
- `tests/test_visual_report.py`
- `tests/test_visual_integration.py`
- `docs/agent/M9_ENGINEERING_REPORT.md` (this file)

## 4. Files modified

- `src/video_agent/main.py` (adds only the `visual` and `analyze` subcommands)
- `docs/PROGRESS.md`

No M1-M8 module was rewritten; no dependency was added.

## 5. Architecture changes

Three flat modules following the project's existing convention:

```
visual_analysis.py    inspect -> sample -> scene/black/freeze/continuity -> representatives
visual_report.py      versioned schema "video_agent.visual_analysis" v1:
                      build, validate, write (never overwrite), load, review
visual_integration.py transcript x visual report -> "video_agent.combined_analysis" v1
```

The M8 boundary is a separate combined report: M8 plans and approval states are
never loaded for writing and never modified.

## 6. Real capabilities implemented

- **Video inspection:** duration, dimensions, rational frame rate, average frame
  rate and VFR heuristic, codec, pixel format, frame count, rotation, audio
  presence/codec/duration. Rejects missing, empty, corrupt or video-less files
  with clear errors; handles spaces and Unicode paths.
- **Frame sampling:** one FFmpeg pass (`fps` + `scale`), bounded by interval,
  max frames and thumbnail width; frames decoded one at a time into a job-local
  temp folder and removed afterwards.
- **Scene detection:** sampled-frame histogram/brightness difference with a
  configurable threshold and minimum scene duration; boundaries classified
  strong/moderate/weak/uncertain, rejected boundaries keep their reason.
- **Black-frame detection:** complete black, near black and dark-questionable
  intervals with durations, extent (brief/extended), measurements
  (min/max mean luma, max pixel luma, samples), fade notes and confidence.
- **Freeze candidates:** runs of visually identical samples only; two sparse
  similar frames are explicitly reported as insufficient evidence.
- **Representative frames:** persisted per scene with timestamp and a reason;
  duplicates avoided; capped per scene.
- **Continuity:** brightness jumps, strong discontinuities and suspiciously
  similar adjacent scenes, each with measurements and confidence.
- **Combined analysis:** transcript/scene associations, speech across scene
  changes, cuts near sentence boundaries, black/static interruptions during
  speech and long speech in low-variation scenes - each finding carries
  segment IDs, scene IDs, time range, evidence, explanation and confidence.

## 7. Safety controls preserved

- Source videos are only read; all artifacts go under `output/m9/`.
- Reports and combined reports never overwrite existing files.
- No AI model is loaded; no editing decision is executed; M8 approval states
  are never touched (regression-tested by hashing an M8 plan before/after).
- Findings are structural measurements only - no object/person/product claims.

## 8. Unit-test results

New M9 tests: **40, all passing** (22 analysis, 10 report/CLI, 8 integration/CLI).

## 9. Full-suite results

`python -m unittest discover -s tests`:

- **258 tests: 257 passed, 0 failed, 0 errors, 1 skipped** (the M5b opt-in
  real-model test). All 218 M1-M8 tests still pass.

Two regressions were caught by the full suite during development and fixed:
a shadowed `format_review` import (M8 review printed the M9 format) and a
shadowed `load_transcript` import in `main.py`. Both are covered by existing
tests.

## 10. Real-footage validation completed

- `Videos\Dropshipping\Day-1` is **still unavailable** (checked 2026-12-17).
- Substitute: real product footage `snaptik_7714821246780951828_v3.mp4`
  (34.3 s, 576x576, H.264/AAC) - analysed read-only.
- Results: 34 sampled frames, 5 scenes, 4 accepted boundaries, 3
  dark-questionable intervals (correctly not called black), 0 freeze
  candidates, 9 representative frames (all exist), validation passed.
- Every timestamp is within the video; scenes reference the correct source;
  temporary frames were cleaned up; the source SHA-256 is unchanged.
- Two runs produced **identical** analysis sections (only job ID, timestamp,
  processing times and per-job frame paths differ by design).
- M8 outputs: untouched (nothing in `output/m8` was accessed).

## 11. Real-world tests pending

- Analysis of the actual `Day-1` dropshipping footage (not on disk).
- Human viewing of representative frames / scenes (I cannot watch video).
- Combined analysis on a fully real M1-M5 chain (the combined path is covered
  by automated tests and a synthetic CLI run).

## 12. Performance measurements (measured on this laptop)

Real 34.3 s footage, 576x576, interval 1.0 s:

| Phase | Time |
|---|---|
| FFprobe inspection | 0.15-0.20 s |
| Frame sampling (34 frames) | 1.7-2.3 s |
| Scene/black/freeze/continuity analysis | ~0.001 s |
| Representative frames | ~0.02 s |
| **Total wall time** | **3.5-4.3 s** |
| **Peak working set (process tree)** | **38.6 MB** |

Resource notes: one video at a time, at most 120 sampled frames by default,
one frame in memory at a time, no multiprocessing, no model loading.

## 13. Known limitations

- Scene boundaries are only as precise as the sampling interval.
- A visual change is not a semantic scene change (camera moves, zooms,
  lighting and flashes all trigger differences).
- Black/dark classification is luminance-based; fades and dark product shots
  can be ambiguous and are marked low confidence instead of guessed.
- Freeze detection uses sampled frames; it can miss short freezes and cannot
  prove a segment is frozen - findings are review candidates.
- VAD-like speech information is not used; combined findings rely on
  transcript timestamps, and alignment without an M4 assembly report is an
  estimate (warned in the report).
- No object, person or product recognition is claimed anywhere.

## 14. Instructions for the next milestone

Suggested M10: burn captions onto the review video (SRT -> rendered subtitles
with Pillow or FFmpeg `subtitles` when available) and/or export an editor
timeline (FCPXML) from the combined M8/M9 evidence. Keep the same rules:
read-only sources, versioned reports, deterministic output, no unverified
claims.
