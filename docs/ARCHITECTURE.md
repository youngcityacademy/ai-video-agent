# Architecture

## Overview

AI Video Agent is a set of small, single-purpose modules wired together by a
CLI (`src/video_agent/main.py`). Every stage reads files, writes its own
artifacts and hands a manifest or report to the next stage. There is no server,
no database and no background process.

## Modules

| Module | Responsibility |
|---|---|
| `ffmpeg_manager.py` | Find and verify FFmpeg/FFprobe (newest CapCut install, or explicit paths) |
| `media_scanner.py` | Discover media, FFprobe metadata (`MediaInfo`), probing timeout |
| `contact_sheets.py` | Sample frames and build labelled JPEG contact sheets with Pillow |
| `manifest.py` | Job IDs and the M1 JSON manifest |
| `selection.py` | Timestamp parsing, manifest loading, segment validation |
| `cutter.py` | Cut one validated segment (copy or re-encode), verify output |
| `batch.py` | Validate a batch job descriptor (manifest + clips) |
| `batch_runner.py` | Execute a batch, write per-clip edit lists and the combined EDL |
| `edit_list.py` | Per-clip edit lists, M2 manifest, UTF-8 JSON writer |
| `assembly.py` | Validate an M3 EDL into an ordered assembly plan |
| `normalization.py` | Uniform target profile, encoder verification, per-clip normalization |
| `assembler.py` | Normalize → concat → verify → atomic finalize → assembly report |
| `transcription.py` | FFmpeg audio → float32 → faster-whisper; VAD; validated segments |
| `captions.py` | Map clip-relative captions onto the final timeline; refine; SRT/VTT |
| `edit_analysis.py` | Transcript normalization, deterministic analysis, decision proposals |
| `edit_plan.py` | Versioned edit-plan EDL, validation, approval state machine |
| `exporter.py` | Validated editor-handoff package (manifest, SRT/VTT validation, hashes) |
| `visual_analysis.py` | Sampling, scene detection, black/dark intervals, freeze candidates, continuity |
| `visual_report.py` | Versioned visual-analysis report: validation, serialization, review |
| `visual_integration.py` | Combined M8/M9 cross-modal evidence report |

## Data flow

```
footage
  └─ scan ──────────────► M1 manifest (JSON)
       └─ cut / batch ──► M2/M3 clips + edit lists + combined EDL
            └─ assemble ► M4 review video + assembly report
                 └─ transcribe ► M5 transcript (JSON)
                      ├─ caption ► SRT/VTT + caption report
                      ├─ plan ───► M8 edit plan EDL (approval states)
                      └─ analyze + visual ► M9 combined evidence report
                           └─ export ► validated handoff package
```

## Design principles

1. **Never overwrite.** New outputs get numbered variants; exports require
   `--overwrite`.
2. **Never modify sources.** Every stage opens footage read-only.
3. **Evidence over inference.** Visual and transcript findings carry measured
   evidence, a confidence label and no semantic claims the tool cannot verify.
4. **Nothing silently dropped.** Failed files, skipped clips and dropped
   captions are always recorded with a reason.
5. **Validate before acting.** Batch jobs, EDLs, plans and exports are fully
   validated before any output is created.
6. **Verify after acting.** Cut clips, normalized intermediates and final videos
   are re-probed; success is never assumed from an exit code.
7. **Bounded resources.** One video at a time, capped frame samples, one frame
   in memory, no multiprocessing, no large models.
8. **Deterministic output.** Reports are stable except measured processing
   times and job IDs/timestamps.

## Data formats

All formats are UTF-8 JSON (no BOM recommended) with explicit schema versions
where they are long-lived:

| Format | Producer | Key fields |
|---|---|---|
| M1 manifest | `scan` | `job_id`, `videos[]` (`source_path`, `duration_seconds`, streams), `failures[]` |
| M3 EDL | `batch` | `clips[]` (`clip_index`, `status`, `output_path`, `output_duration_seconds`, `error`), `sources[]`, `summary` |
| M4 assembly report | `assemble` | `clips[]` (`position`, `clip_index`, `normalized_duration_seconds`), `final_output`, `summary` |
| M5 transcript | `transcribe` | `clips[]` (`clip_id`, `clip_index`, `status`, `segments[]`, `warnings[]`), `engine.vad` |
| M8 edit plan | `plan` | `schema: video_agent.edit_plan`, `decisions[]` with `approval`, `timeline` |
| M9 visual report | `visual` | `schema: video_agent.visual_analysis`, `scenes[]`, `black_frames[]`, `representative_frames[]`, `validation` |
| M9 combined report | `analyze` | `schema: video_agent.combined_analysis`, `associations[]`, `findings[]` |
| M6 export | `export` | `manifest.json` (paths, sizes, SHA-256), `validation_report.json` |

## Safety model

- Policy is enforced by validation, not by trust: paths are checked, sources
  are read-only, and every write target is computed to be free before use.
- Long-running FFmpeg work cleans up partial files on failure or interruption.
- Sensitive values are never logged; transcripts contain speech text only
  because the user explicitly asked for it.

## Hardware envelope

Target: HP EliteBook 8560p (i5-2540M, 2C/4T, 12 GB RAM, Intel HD 3000,
Windows 10). Measured peaks: ~260 MB for transcription, ~39 MB for visual
analysis, one encode at a time for assembly.
