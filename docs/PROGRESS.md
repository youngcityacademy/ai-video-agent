# Progress

## Milestone

- M1 - Media Ingestion & Contact Sheet Generator: **COMPLETE** (2026-12-10).
- M2 - Frame Selection & Clip Cutting: **COMPLETE** (2026-12-10).
- M3 - Batch Processing & Combined EDL: **COMPLETE** (2026-12-10).
- M4 - Sequence Assembly: **COMPLETE** (2026-12-11).
- M5a - Speech engine benchmark: **COMPLETE** (2026-12-13) - faster-whisper selected.
- M5b - Local transcription and captions: **COMPLETE** (2026-12-13).
- M5c - Transcription quality and reliability: **COMPLETE** (2026-12-13).
- M6 - Editor handoff and export packaging: **COMPLETE** (2026-12-13).
- M7 - Real-world editing validation: **COMPLETE with documented substitution** (2026-12-16).
- M8 - Transcript-driven edit planning: **COMPLETE** (2026-12-16).
- M9 - Visual scene understanding: **COMPLETE** (2026-12-17).

## Completed tasks - M1

- [x] Project created at `C:\Users\jayson\AI-VIDEO-AGENT` (isolated from GIFTORA).
- [x] FFmpeg/FFprobe discovery from the newest CapCut installation.
- [x] FFprobe metadata extraction (video, audio, file).
- [x] Contact sheet generation (max 12 frames, 320 px thumbs, labels, JPEG).
- [x] Never overwrites an existing sheet (numbered variants).
- [x] Temporary frame files cleaned up automatically.
- [x] UTF-8 JSON manifest with successes and failures.
- [x] CLI: `scan <dir> [--recursive]`, `doctor`, optional explicit FFmpeg paths.
- [x] Graceful per-file error handling; scan continues after failures.

## Completed tasks - M2

- [x] `selection.py`: timestamp parsing (`SS`, `MM:SS`, `HH:MM:SS[.mmm]`),
      manifest loading/validation, video resolution by index/name/path,
      segment boundary validation, edit-decision preview.
- [x] `cutter.py`: FFmpeg cutting with `auto`/`copy`/`reencode` modes,
      keyframe-alignment probe, argument-list subprocess calls, unique output
      names, partial-file cleanup on failure, output verification with FFprobe.
- [x] `edit_list.py`: per-clip edit lists, M2 manifest, UTF-8 JSON writer.
- [x] CLI: `cut <manifest> --select VIDEO START END [...]` with `--mode`,
      `--codec`, `--output-dir`, `--dry-run`, `--ffmpeg/--ffprobe`.
- [x] M1 manifest is only read, never modified.
- [x] M2 job outputs isolated under `output/m2/<job-id>/`.

## Completed tasks - M3

- [x] `batch.py`: strict batch descriptor validation (job-level and
      per-clip), reusing M2 manifest loading, source resolution and
      timestamp parsing; whole job validated before any output exists.
- [x] `batch_runner.py`: sequential execution through the M2 cutter,
      isolated `output/m3/<job-id>/` directories, numbered job dirs on
      collision, per-clip success/failure tracking, combined EDL.
- [x] Combined EDL with sources, requested/resolved modes, statuses,
      output durations, edit-list paths and errors.
- [x] Per-clip edit lists preserved (M2 format).
- [x] CLI `batch <job.json>` with `--dry-run`, `--output-dir`,
      `--ffmpeg`, `--ffprobe`; M1 `scan`/`doctor` and M2 `cut` unchanged.
- [x] Optional clip names (renamed after cutting, collision-safe).

## Completed tasks - M4

- [x] `assembly.py`: M3 EDL loading and validation into an ordered plan;
      failed entries skipped and recorded, `--strict` aborts on any failure,
      a missing file for a successful entry aborts (never silent).
- [x] `normalization.py`: uniform target profile (largest even canvas,
      fps capped at 30, scale+pad, silent audio for muted clips), encoder
      verification with a functional test, documented `mpeg4` fallback,
      verified intermediates, one automatic retry for encoder crashes.
- [x] `assembler.py`: probe -> profile -> normalize sequentially -> concat
      demuxer -> FFprobe verification -> atomic rename -> report; partial
      outputs and temp files cleaned up on failure.
- [x] CLI `assemble <edl> [--dry-run] [--strict] [--output-dir]
      [--resolution WxH] [--fps] [--video-bitrate] [--ffmpeg/--ffprobe]`;
      M1-M3 commands unchanged.
- [x] Full M1 -> M2 -> M3 -> M4 pipeline demonstrated on synthetic footage.

## Completed tasks - M5

- [x] M5a benchmark: whisper.cpp v1.8.3 (x64 crashes - needs AVX2; 32-bit works at 0.30x
      realtime, 206 MB) vs faster-whisper 1.2.1 (7x realtime, 237 MB); both 0% WER.
      faster-whisper selected; reports in `output/m5a/`.
- [x] Project-local `.venv` with pinned dependencies (requirements.txt); global Python untouched.
- [x] `transcription.py`: FFmpeg -> float32 samples -> faster-whisper; lazy model loading;
      per-clip records with statuses for missing/empty/corrupt audio, FFmpeg and model failures.
- [x] `captions.py`: M4-report timeline mapping with clamping/validation, SRT + WebVTT rendering,
      caption report with dropped entries and warnings.
- [x] CLI `transcribe <edl>` and `caption <transcript> --assembly-report <report>`.
- [x] Model stored in `models/faster-whisper` (git-ignored), reused from the M5a cache and
      verified to load offline.
- [x] Full M1 -> M5 pipeline demo on synthetic SAPI speech.

## Completed tasks - M5c

- [x] VAD integrated via faster-whisper's bundled Silero model (offline, onnxruntime,
      no new dependency, no download); enabled by default with `--no-vad` opt-out.
- [x] VAD availability checked per job; per-clip retry without VAD on failure,
      both recorded (never silently).
- [x] Segment validation: empty/invalid timestamps dropped with warnings,
      out-of-range timestamps clamped; uncertain segments flagged
      (`high_no_speech`, `low_confidence`, `high_compression`, `repeated_text`)
      instead of rewritten or deleted.
- [x] Caption refinement: proportional splitting inside the original span,
      2-line/42-char wrapping, overlap trimming/dropping, short-cue extension
      into silence, every adjustment recorded in the caption report.
- [x] Benchmark M5b vs M5c on identical audio (see below).

## Completed tasks - M6

- [x] `exporter.py`: resolves a completed M5b job (transcript, SRT/VTT,
      caption report) into all export inputs via the EDL and M4 report.
- [x] Package builder: organized `output/exports/<job-id>/` with
      `video/`, `captions/`, `metadata/`, `manifest.json` and
      `validation_report.json`; atomic temp-dir finalization; no overwrite
      without `--overwrite`.
- [x] Validation: readable video, duration vs assembly metadata, SRT/VTT
      parsing, caption end within the video, JSON validity, required files,
      manifest path resolution, optional-artifact warnings.
- [x] CLI `export <job-id>` with `--assembly-report`, `--m5-dir`,
      `--output-dir`, `--overwrite`, `--ffmpeg/--ffprobe`.
- [x] Editor compatibility documented honestly (MP4/SRT/VTT/JSON verified;
      FCPXML investigated but not shipped because no editor is installed to
      test import).

## Completed tasks - M8

- [x] `edit_analysis.py`: M5 transcript loading/normalization with stable
      segment IDs, problem reporting, deterministic analysis (sentence
      boundaries, repetition, speech gaps, flags, key phrases) and decision
      proposals.
- [x] `edit_plan.py`: versioned `video_agent.edit_plan` EDL schema,
      validation checks, deterministic serialization, round-trip loading,
      approval state machine (`pending -> approved/rejected`) and review
      formatting.
- [x] CLI `plan` subcommand: create, `--review`, `--approve`, `--reject`
      with `--plan`, `--output-dir`, `--gap-threshold`.
- [x] Proposed timeline recomputed from approved decisions only.
- [x] Full engineering report: `docs/agent/M8_ENGINEERING_REPORT.md`.

## M7 validation findings

- **Blocker:** `Videos\Dropshipping\Day-1` does not exist and
  `Day-1-Final` is empty (only extracted frames exist in `_work_day1`).
  Validation therefore used read-only copies of two real product videos
  from `Downloads` (576x576 H.264/AAC, 34 s and 78 s) - clearly a
  substitute, not the requested Day-1 footage.
- **Pipeline:** scan -> batch (3 clips, mixed auto/reencode) -> assemble
  (24.789 s review, 576x576 H.264/AAC) -> transcribe (3/3 clips, VAD on)
  -> captions (10 cues, 0 dropped, 3 recorded adjustments) -> export
  (**18/18 validation checks passed**).
- **Timing (this laptop, 2 threads):** scan 14.7 s, batch 5.2 s,
  assemble 9.6 s, transcribe 40.0 s, captions 1.2 s, export 1.9 s.
  Peak working set: 260.6 MB (transcription); other stages measured
  33-41 MB for the main process (FFmpeg child peaks are not fully counted).
- **A/V sync:** review video 24.768 s vs audio 24.727 s (41 ms delta - within
  one frame; no meaningful desync).
- **Clip accuracy:** re-encoded clips 8.023 s for 8.0 s requests; one
  stream-copied clip 8.677 s (keyframe-bound, known limitation).
- **Transcript quality:** tiny.en produced readable English but with clear
  errors on fast/musical speech (e.g. "Fxbad there", "Hey Jordan, if you're
  AIA, just don't build your door"), and those segments were not flagged.
  Honest limitation: flags are heuristics, not accuracy guarantees.
- **Source integrity:** SHA-256 of all source videos unchanged.
- **No code fixes were required** by these findings.

## Completed tasks - M9

- [x] `visual_analysis.py`: video inspection (VFR, rotation, audio), bounded
      frame sampling, scene detection, black/dark intervals, freeze
      candidates, representative frames, continuity findings.
- [x] `visual_report.py`: versioned `video_agent.visual_analysis` v1 report
      with validation, deterministic serialization, round-trip loading,
      no-overwrite writes and CLI review.
- [x] `visual_integration.py`: combined `video_agent.combined_analysis` v1
      report aligning transcript segments with visual scenes (M8 plans are
      never modified).
- [x] CLI `visual` and `analyze` commands with configurable parameters.
- [x] Real-footage validation on substitute footage (Day-1 still missing).

## Post-M9: CapCut 2011 real-world test

- Validated the M1-M9 pipeline against the user's real CapCut project
  (`com.lveditor.draft\2011`, 18 min timeline, 4.6 h of editing).
- Project and media untouched (SHA-256 verified); no missing media; the
  historical IMG_2187 orphan was not found.
- 720p timeline fully scanned, analyzed (M9: 20 scenes), transcribed,
  planned (M8: 96 pending decisions) and combined M8/M9.
- 4K HEVC source (17.5 min): no detectable speech even after loudness
  normalization (VAD probe confirms) - correctly skipped.
- Short review chain: 120 s review assembled, 32 caption cues, export
  18/18 checks.
- **Fixed:** M4 assembly failed for relative `--output-dir` paths (concat list
  resolved against the wrong folder). The assembler now resolves the output
  root to an absolute path; regression test added.
- Documented (not fixed): M8 zero-length boundary decisions fail M8's own
  validator; stale caption reports can shadow newer ones on export.
- Details: `docs/agent/CAPCUT_2011_REAL_WORLD_TEST.md`.

## Post-M11: CI repair (published repository)

- [x] `test_edit_list` compares filesystem identity (canonical long path)
      instead of raw path strings - Windows CI hands out 8.3 short paths
      (`RUNNER~1`) for the same location. Regression test added for
      equivalent Windows path representations (separators, case, 8.3).
- [x] `test_ffmpeg_manager` CapCut-preference test now uses isolated
      synthetic version folders (9.9.9 vs 9.10.0) instead of the machine's
      real installation, so it cannot pick up a PATH executable on CI; the
      PATH fallback keeps its own dedicated test.

## M11 - Real-world validation

- [x] Full M1-M10 chain executed on owner-approved footage (OneDrive
      `VideosDropshippingDay-1`): all nine stages exit 0, export 18/18 checks,
      review 120.084 s at 1280x720.
- [x] Source SHA-256 hashes unchanged before/after.
- [x] CapCut draft export: verdict **not established** (undocumented
      version-specific schema, machine-specific platform fields, import
      unverifiable without a supervised CapCut GUI test). Validated
      alternatives: M6 export package and M8 plan EDL.
- [ ] GitHub publication: blocked on `gh` authentication and legal copyright
      holder confirmation.
- Details: `docs/agent/M11_REAL_WORLD_VALIDATION.md`.

## Post-M10: GitHub readiness pass

- [x] Packaging metadata (`pyproject.toml`) with a `video-agent` console
      script; editable install verified in the project venv.
- [x] Professional README, `docs/ARCHITECTURE.md`, `CONTRIBUTING.md`,
      `.env.example`.
- [x] Fixes: dark-questionable findings now carry their `extent`; batch job
      files with a UTF-8 BOM are accepted (PowerShell 5.1 default).
- [x] Secret scan of all tracked files: no credentials found.
- [x] Windows GitHub Actions CI workflow (compile check, full suite, CLI smoke).
- [x] MIT LICENSE added (holder: the verified Git author identity).
- [x] FFmpeg discovery now falls back to a PATH installation when CapCut is
      absent (makes CI and non-CapCut machines work).

## Post-M9: robustness hardening (M10)

- [x] M8: potential-boundary decisions between contiguous segments now anchor
      on the referenced segment instead of a zero-length range, so M8's own
      validator passes (regression tests in analysis and plan suites).
- [x] M5: very quiet audio is amplified before VAD/Whisper (capped, clipped,
      recorded as a transcript warning) - motivated by the 4K footage whose
      speech was inaudible to VAD at its original level.
- [x] FFprobe timeout is configurable through `VIDEO_AGENT_FFPROBE_TIMEOUT`
      (default 120 s). `-nostdin` was tried and reverted: CapCut's FFprobe
      build rejects it ("Option not found"), which the full suite caught.

## Test results

Command: `python -m unittest discover -s tests`

- M1: 31 tests - all passed.
- M2: 33 tests - all passed.
- M3: 24 tests - all passed (descriptor validation, multi-source/multi-clip
  runs, mixed modes, partial failures, mocked FFmpeg/FFprobe failures,
  duplicate job protection, dry-run, EDL correctness, source integrity).
- M4: 29 tests - all passed (EDL planning, profile selection, encoder checks,
  normalization incl. silent-audio, assembly, mocked failures, duplicate
  protection, dry-run, CLI, source integrity).
- M5b: 25 tests - 24 passed, 1 opt-in real-model test skipped by default
  (passes when `VIDEO_AGENT_REAL_MODEL_TEST=1`; verified on this machine).
- M5c: 18 tests - all passed (VAD on/off, VAD-unavailable job fallback,
  per-clip VAD retry, region/timestamp preservation, quality flags, repeated
  text, invalid timestamps, very short audio, caption split/wrap/overlap/
  extension, SRT-VTT consistency, adjustments in report).
- M6: 20 tests - all passed (SRT/VTT parsers, complete export, missing
  video/captions, missing caption report, invalid SRT/VTT/metadata, missing
  source reference, caption overflow, duration mismatch, duplicate export
  protection, no package on failure, CLI).
- M8: 37 tests - all passed (transcript normalization edge cases, analysis
  categories, decision determinism, EDL schema/validation, approval
  transitions, timeline effects, CLI).
- M9: 40 tests - all passed (media inspection, sampling, scenes, black/dark,
  freeze evidence rules, representatives, continuity, report validation,
  serialization, M8 integration, CLI).
- Post-M9 hardening: 9 tests (M8 boundary anchoring, quiet-audio
  conditioning, FFprobe timeout configuration) plus the relative-path
  assembly regression test.
- Total: **268 tests, 0 failures, 0 errors, 1 skipped (opt-in)** on this machine
  (integration tests ran against CapCut FFmpeg 1.0.0-401a53202a).
- M9 real-footage run (34.3 s substitute footage): 5 scenes, 3 dark-questionable
  intervals, 9 representative frames, validation passed, 3.5-4.3 s wall time,
  38.6 MB peak, source hash unchanged, two runs identical.
- M5c benchmark (same audio, tiny.en, 2 threads):
  - padded speech: M5b 7.94 s -> M5c 3.48 s (same 4 segments, same text);
  - silence: M5b hallucinated "You" -> M5c skipped (0.26 s);
  - music/noise: M5b junk "." segment -> M5c skipped (0.23 s);
  - peak working set: 240.8 MB -> 260.2 MB.
- Full pipeline demo (SAPI speech, 2 sources, 3 clips): M1 scan -> M3 batch ->
  M4 assembly (23.5 s review) -> M5 transcription (3/3 clips) -> captions
  (5 cues, 0 dropped, 0 warnings); input SHA-256 hashes unchanged.
- Full pipeline demo (temp folder, 2 sources: 320x240 with audio and
  480x270 silent, 4 mixed-mode clips):
  - M1 scan OK, M3 batch OK (4 clips + EDL);
  - M4 dry-run created nothing;
  - M4 assembled a 480x270 @ 12 fps review MP4 (7.573 s), AAC 48 kHz stereo;
  - full decode pass clean (playable), all source SHA-256 hashes unchanged.
- End-to-end M3 demo (temp folder, 2 sources + 1 corrupt source,
  5 requested clips, mixed auto/copy/reencode):
  - dry-run created no output directory;
  - invalid job rejected with exit 2 and a precise message;
  - real run: 4 clips + 4 edit lists + `edl.json`, 1 corrupt source
    recorded as failed with its FFmpeg error (exit 1);
  - every output verified with FFprobe;
  - source SHA-256 hashes unchanged.

## Known problems

- None blocking. Minor notes:
  - Stream-copy cuts are keyframe-bound; durations can overshoot the request
    (observed 1.9 s for a requested 1.5 s). Use `--mode reencode` for accuracy.
  - PowerShell shows native stderr as "Exit code 1" even when unittest passes;
    the real Python exit code was verified with `cmd /c`.
  - CapCut FFmpeg has no `drawtext`/`subtitles` filters (not used).
  - Console may garble Unicode names depending on the code page; files on
    disk keep correct names.
  - The MediaFoundation encoder can crash on this old GPU; M4 retries once,
    a second crash aborts the job (documented).
  - Concatenated output may show a misleading `r_frame_rate` in FFprobe
    (frame count and `avg_frame_rate` are correct).
  - JSON saved as UTF-8 **with BOM** (PowerShell 5.1 `Set-Content -Encoding UTF8`)
    is rejected with a clear message; save job/EDL files without a BOM.

## Git checkpoint

- `a286055` M1: complete media ingestion and contact sheet generator
- `c04994e` M2: add timestamp-based clip selection and FFmpeg cutting engine
- `d080d4d` M3: add batch video processing and combined edit decision lists
- M4 commit created after full verification (see `git log`).

## Next milestone

M6 - (suggested) Caption burn-in and export presets: render captions onto the
review video, or export a CapCut-compatible timeline description, still
offline and without automatic editing decisions.
