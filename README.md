# AI Video Agent

A local, deterministic video-processing toolkit for low-spec Windows machines:
scan footage, cut and batch clips, assemble review videos, transcribe speech,
generate captions, plan edits from transcripts, analyze visual structure, and
package validated editor handoffs.

Everything runs **offline on the CPU**. No cloud services, no accounts, no
uploads, and no AI model is loaded unless you explicitly run the transcription
commands.

## Status

All milestones are complete and tested on the target laptop:

| Milestone | Capability |
|---|---|
| M1 | Video scanning, FFprobe metadata, contact sheets, JSON manifests |
| M2 | Timestamp-based clip selection and FFmpeg cutting |
| M3 | Validated batch jobs and combined edit decision lists |
| M4 | Sequence assembly into one normalized, verified review video |
| M5a/M5b/M5c | Offline Whisper transcription (faster-whisper `tiny.en`), VAD, caption generation |
| M6 | Validated editor-handoff export packaging |
| M7 | Real-footage pipeline validation |
| M8 | Transcript-driven edit planning with explicit approvals |
| M9 | Visual scene analysis and combined M8/M9 evidence reports |
| M10 | Robustness hardening from real-world findings |
| M11 | Real-footage pipeline validation; CapCut draft-export verdict documented |

Real-world validation against an actual CapCut project is documented in
[`docs/agent/CAPCUT_2011_REAL_WORLD_TEST.md`](docs/agent/CAPCUT_2011_REAL_WORLD_TEST.md).

## Features

- **Ingestion:** case-insensitive discovery of `.mp4 .mov .mkv .avi .webm .m4v`,
  recursive scanning, per-file error isolation, FFprobe metadata (video, audio
  and file), contact sheets with timestamp labels.
- **Cutting:** frame-accurate re-encode or fast keyframe-aligned stream copy,
  automatic mode selection, verified outputs, never overwrites.
- **Batch & assembly:** whole-job validation before any output, per-clip
  success/failure tracking, combined EDL, uniform normalization
  (scale + pad, never stretched, silent audio for muted clips), concatenation,
  FFprobe verification and atomic finalization.
- **Speech:** local faster-whisper transcription with Silero VAD, structured
  per-clip transcript records, uncertain segments flagged (never rewritten),
  SRT/WebVTT captions mapped onto the assembled timeline.
- **Planning:** deterministic transcript analysis (sentence boundaries,
  repetition, pauses, flags, key phrases), a versioned edit-plan EDL, and an
  approve/reject workflow where only approved decisions can change the
  proposed timeline.
- **Visual analysis:** sampled-frame scene detection, black/dark intervals,
  freeze candidates, representative frames and continuity findings - all
  evidence-based, with no claims of object or scene understanding.
- **Export:** a validated editor handoff package (MP4, SRT, VTT, metadata) with
  a manifest of sizes and SHA-256 hashes.

## Architecture

Modules live flat under `src/video_agent/` and are wired together by the CLI in
`main.py`:

```
scan      media_scanner -> contact_sheets -> manifest
cut       selection -> cutter
batch     batch -> batch_runner -> cutter -> edit_list (EDL)
assemble  assembly -> normalization -> assembler
transcribe transcription (FFmpeg audio -> faster-whisper)
caption   captions (transcript + assembly report -> SRT/VTT)
plan      edit_analysis -> edit_plan (versioned plan EDL + approvals)
visual    visual_analysis -> visual_report
analyze   visual_analysis + edit_analysis -> visual_integration
export    exporter (validated package)
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for module responsibilities,
data formats and design principles.

Project documents: [Architecture](docs/ARCHITECTURE.md) ·
[Security & assurance](docs/SECURITY.md) · [Dependency assurance](docs/DEPENDENCY_ASSURANCE.md) ·
[Test strategy](docs/TEST_STRATEGY.md) · [Reliability](docs/RELIABILITY.md) ·
[Release assurance](docs/RELEASE_ASSURANCE.md) · [V1.1 assurance report](docs/V1.1_ASSURANCE_REPORT.md) ·
[Progress](docs/PROGRESS.md)

## Requirements

- Windows 10/11 (developed on Windows 10 Pro 22H2, 64-bit)
- Python 3.11+ (tested with 3.13.15)
- FFmpeg and FFprobe - by default discovered from a CapCut installation
  (`%LOCALAPPDATA%\CapCut\Apps\<version>\`), or pass `--ffmpeg/--ffprobe`
- ~75 MB of disk for the `tiny.en` speech model (only for transcription)

Tested hardware envelope: HP EliteBook 8560p - Intel Core i5-2540M
(2 cores / 4 threads), 12 GB RAM, Intel HD 3000, no NVIDIA GPU. Everything is
sequential and bounded for that machine.

## Installation

### Option A - run from the repository (no packaging)

```powershell
cd C:\Users\jayson\AI-VIDEO-AGENT
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
python -m video_agent.main doctor
```

### Option B - install the package and console script

```powershell
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\video-agent.exe doctor
```

`pip install -e .` installs only the lightweight core (NumPy + Pillow). The
speech engine is an extra: `pip install -e ".[speech]"`.

### Speech model

The `tiny.en` model (~75 MB) is **not** committed. Place it in
`models/faster-whisper` (or point `VIDEO_AGENT_MODEL_DIR` elsewhere). If it is
missing, the first transcription run downloads it from Hugging Face; after
that everything works fully offline.

## Configuration

The application reads **process environment variables** (it does not load a
`.env` file itself):

| Variable | Default | Purpose |
|---|---|---|
| `VIDEO_AGENT_MODEL_DIR` | `<project>/models/faster-whisper` | Where the Whisper model is cached |
| `VIDEO_AGENT_FFPROBE_TIMEOUT` | `120` | Seconds FFprobe may take (raise on a loaded machine) |

See [`.env.example`](.env.example) for a template.

## Quick start

```powershell
$env:PYTHONPATH = "src"
python -m video_agent.main doctor

# 1. scan footage
python -m video_agent.main scan "C:\Videos" --recursive

# 2. cut clips from the new manifest
python -m video_agent.main cut manifests\<job>.json --select 0 0:10 0:25

# 3. assemble a review video
python -m video_agent.main assemble output\m3\<job>\edl.json

# 4. transcribe and caption
python -m video_agent.main transcribe output\m3\<job>\edl.json
python -m video_agent.main caption output\m5b\transcripts\<job>.json --assembly-report output\m4\<job>\assembly_report.json

# 5. plan, package, analyze
python -m video_agent.main plan output\m5b\transcripts\<job>.json
python -m video_agent.main export <m5b-job-id>
python -m video_agent.main visual "C:\Videos\clip.mp4"
```

## CLI reference

| Command | Purpose |
|---|---|
| `doctor` | Environment readiness (FFmpeg, Pillow, NumPy, output dir) |
| `scan <dir> [--recursive] [--max-frames 1-12]` | Metadata + contact sheets + manifest |
| `cut <manifest> --select VIDEO START END [...] [--mode auto\|copy\|reencode] [--dry-run]` | Cut clips |
| `batch <job.json> [--dry-run]` | Multi-clip batch + combined EDL |
| `assemble <edl> [--dry-run] [--strict] [--resolution WxH] [--fps N]` | Review video |
| `transcribe <edl> [--model tiny.en] [--no-vad]` | Local speech transcription |
| `caption <transcript> --assembly-report <report> [--format srt\|vtt\|both]` | Subtitles |
| `plan <transcript>` / `plan --review <plan>` / `plan --approve ID --plan <plan>` | Edit planning + approvals |
| `visual <video>` / `visual --review <report>` | Visual structure analysis |
| `analyze <video> --transcript <t.json> [--assembly-report <r.json>]` | Combined M8/M9 evidence |
| `export <job-id> [--overwrite] [--assembly-report <r.json>]` | Validated editor handoff |

Exit codes: `0` success, `1` completed with some failures, `2` invalid input or
fatal configuration problem.

## Output layout

All artifacts live under `output/` (git-ignored):

```
output/
├── <contact sheets>.jpg          M1
├── m2/<job>/                     clips + edit lists + manifest
├── m3/<job>/                     clips/ edit_lists/ edl.json
├── m4/<job>/                     review.mp4 + assembly_report.json
├── m5b/                          transcripts/ captions/ reports/
├── m8/plans/                     versioned edit-plan EDLs
├── m9/<job>/                     visual_report.json + representative frames
└── exports/<job-id>/             validated handoff package
```

Nothing is ever overwritten: colliding outputs get numbered variants
(`name_1.mp4`), and exports require an explicit `--overwrite`.

## Testing

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

- 268 tests (1 opt-in skip) on this machine.
- Integration tests need FFmpeg and skip cleanly without it; they always use
  synthetic media in temporary folders - never your footage.
- The real `tiny.en` test is opt-in:
  `$env:VIDEO_AGENT_REAL_MODEL_TEST='1'` (requires the local model, no internet).
- A Windows GitHub Actions workflow (`.github/workflows/windows-ci.yml`) runs
  the compile check, the full suite and CLI smoke tests on every push/PR.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `FFmpeg/FFprobe: NOT AVAILABLE` | CapCut is not installed; pass `--ffmpeg/--ffprobe` |
| `Job file is not valid JSON` | A BOM is tolerated; check quoting and that it is a JSON object |
| Transcription says the model is missing | Check `models/faster-whisper` or `VIDEO_AGENT_MODEL_DIR` |
| `No speech detected` | VAD found no speech; very quiet audio is amplified automatically (capped at 60x) |
| FFprobe timeout on a loaded machine | Raise `VIDEO_AGENT_FFPROBE_TIMEOUT`; avoid running heavy jobs concurrently |
| `Export already exists` | Use `--overwrite` or a new job |
| Assembly fails on concat | Make sure `--output-dir` is a real path (fixed in M10 for relative paths) |

## Roadmap

- CapCut-compatible draft export (blocked until the Day-1 footage is available).
- Burn-in captions with editor-specific styling.
- FCPXML timeline export (unverified without an installed editor).
- Optional GPU/Metal backends are out of scope for this hardware.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md). In short: keep changes small and
tested, add regression tests for every bug, never weaken existing tests, and
update the docs with the code.

## License

MIT - see [`LICENSE`](LICENSE). Copyright (c) 2026 Jayson Mbugua.

## Security & privacy

- No credentials, tokens or personal data are stored by this project.
- It never uploads footage anywhere; all processing is local.
- Generated artifacts, models and virtual environments are git-ignored.
- Threat model, controls, SBOM and incident response: [`docs/SECURITY.md`](docs/SECURITY.md).
