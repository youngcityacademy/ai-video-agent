# Progress

## Milestone

- M1 - Media Ingestion & Contact Sheet Generator: **COMPLETE** (2026-12-10).
- M2 - Frame Selection & Clip Cutting: **COMPLETE** (2026-12-10).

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

## Test results

Command: `python -m unittest discover -s tests`

- M1: 31 tests - all passed.
- M2: 33 tests - all passed.
- Total: **64 tests, 0 failures, 0 errors, 0 skipped** on this machine
  (integration tests ran against CapCut FFmpeg 1.0.0-401a53202a).
- End-to-end demo (temp folder, Unicode filename, 6 s source):
  2 selections from the same source - one re-encoded, one stream-copied -
  both clips + edit lists + M2 manifest generated, source SHA-256 unchanged.

## Known problems

- None blocking. Minor notes:
  - Stream-copy cuts are keyframe-bound; durations can overshoot the request
    (observed 1.9 s for a requested 1.5 s). Use `--mode reencode` for accuracy.
  - PowerShell shows native stderr as "Exit code 1" even when unittest passes;
    the real Python exit code was verified with `cmd /c`.
  - CapCut FFmpeg has no `drawtext`/`subtitles` filters (not used).
  - Console may garble Unicode names depending on the code page; files on
    disk keep correct names.

## Git checkpoint

- `a286055` M1: complete media ingestion and contact sheet generator
- M2 commit created after full verification (see `git log`).

## Next milestone

M3 - (suggested) Batch job descriptors and CapCut-free assembly: read a job
file describing many cuts, validate everything up front, produce all clips
and a combined edit decision list in one run - still without AI models,
CapCut automation or video export.
