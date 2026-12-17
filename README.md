# AI Video Agent

A small, reliable video-ingestion tool for a low-spec Windows machine.
It scans a folder of videos, reads their metadata with FFprobe, builds one
labelled contact sheet per video with FFmpeg + Pillow, and writes a JSON
manifest describing everything it found (including failures).

## Hardware limitations

Designed and tested on:

- Windows 10 Pro 22H2, 64-bit
- Intel Core i5-2540M (2 cores / 4 threads)
- ~12 GB RAM (often only 1-2 GB free)
- Intel HD Graphics 3000 (no CUDA; only MediaFoundation H.264 encode works)
- Python 3.13.15

Because of this the tool processes **one video at a time**, extracts at most
12 frames per video, never loads a whole video into memory, and uses no
multiprocessing or AI models.

## Setup (no new packages)

FFmpeg/FFprobe are taken from your CapCut installation
(`%LOCALAPPDATA%\CapCut\Apps\<version>\`), newest working version first.
Nothing is installed or added to PATH.

Python dependencies: standard library only, plus `Pillow` (required for
contact sheets) and `NumPy`, which are already installed on this machine.

From the project root (`C:\Users\jayson\AI-VIDEO-AGENT`):

```powershell
$env:PYTHONPATH = "src"
python -m video_agent.main doctor
```

## Running the scanner

```powershell
$env:PYTHONPATH = "src"

# scan one folder
python -m video_agent.main scan "C:\Videos"

# include subfolders
python -m video_agent.main scan "C:\Videos" --recursive

# explicit FFmpeg paths if CapCut moves
python -m video_agent.main scan "C:\Videos" --ffmpeg "C:\path\ffmpeg.exe" --ffprobe "C:\path\ffprobe.exe"

# fewer frames per sheet (1-12)
python -m video_agent.main scan "C:\Videos" --max-frames 8
```

Supported extensions: `.mp4 .mov .mkv .avi .webm .m4v` (case-insensitive).
Source files are only ever read, never modified.

Exit codes: `0` all files scanned, `1` scan finished but some files failed,
`2` fatal problem (no FFmpeg found, bad directory).

## Cutting clips (M2)

Cut timestamped segments from videos listed in an M1 manifest:

```powershell
$env:PYTHONPATH = "src"

# preview only - nothing is written
python -m video_agent.main cut manifests\<job>.json --select 0 0:10 0:25 --dry-run

# two segments from the same source
python -m video_agent.main cut manifests\<job>.json --select 0 0:10 0:25 --select 0 1:00 1:30

# force an accurate re-encode (or a fast stream copy)
python -m video_agent.main cut manifests\<job>.json --select 0 10 25 --mode reencode
python -m video_agent.main cut manifests\<job>.json --select 0 10 25 --mode copy
```

### Selection format

`--select VIDEO START END` (repeatable):

- `VIDEO`: manifest index (`0`), file name (`clip.mp4`) or full source path.
  File names that match more than one entry are rejected - use the index.
- `START` / `END`: `SS`, `SS.mmm`, `MM:SS` or `HH:MM:SS[.mmm]`.

Selections are validated against the source duration: negative, reversed,
zero-length and out-of-range segments are rejected. The M1 manifest is only
read, never modified.

### Cut modes

- `auto` (default): stream copy only when the start is keyframe-aligned
  (and the segment is at least 1 s), otherwise re-encode.
- `copy`: fast, lossless, but cuts snap to keyframes - the clip can be
  slightly longer than requested.
- `reencode`: frame-accurate; uses `h264_mf` by default (override with
  `--codec`, e.g. `mpeg4`).

### M2 output structure

Everything goes under `output/m2/<job-id>/`:

```
output/m2/<job-id>/
├── clips/        <source>__<start>-<end>.mp4      (never overwrites)
├── edit_lists/   <clip>.edit.json                 (source, timestamps, mode, codec)
└── manifest.json (selections, clips, failures, summary)
```

## Batch processing (M3)

Run many cuts in one validated job:

```powershell
$env:PYTHONPATH = "src"
python -m video_agent.main batch jobs\batch.json --dry-run
python -m video_agent.main batch jobs\batch.json
python -m video_agent.main batch jobs\batch.json --output-dir output\m3 --ffmpeg "..." --ffprobe "..."
```

### Batch JSON format

```json
{
  "job_id": "product-review-1",
  "manifest": "manifests\\<m1-job>.json",
  "mode": "auto",
  "codec": "h264_mf",
  "output_dir": "output/m3",
  "clips": [
    { "video": 0, "start": "0:10", "end": "0:25", "name": "intro" },
    { "video": "product.mp4", "start": 30, "end": 45, "mode": "reencode", "codec": "mpeg4" }
  ]
}
```

- `manifest` (required): an M1 manifest; relative paths resolve from the job file's folder.
- `clips` (required, non-empty): `video` (index, filename or source path),
  `start`/`end` (same timestamp syntax as M2), optional `name`,
  optional per-clip `mode`/`codec`.
- `job_id`, `mode`, `codec`, `output_dir` are optional job-level defaults.
  `--output-dir` on the CLI overrides the job's `output_dir`.

### Validation rules

The entire job is validated before any output exists. Rejected: malformed
JSON, unknown fields, missing required fields, empty clip list, invalid
timestamps, reversed/zero-length/out-of-range segments, unknown source
references, duplicate clip names, invalid modes/codecs and unsafe job IDs.
`--dry-run` stops after this validation and prints the plan.

### M3 output structure

```
output/m3/<job-id>/
├── clips/        one .mp4 per successful clip (never overwrites)
├── edit_lists/   per-clip edit lists (same format as M2)
└── edl.json      combined edit decision list
```

`edl.json` contains the job ID, creation time, the job and manifest paths,
FFmpeg/FFprobe versions, every referenced source video, a summary
(requested / succeeded / failed) and one entry per requested clip with:
source identifiers, start/end, requested and resolved cut mode, clip name,
status, output path, actual output duration, edit-list path and error text
when it failed.

### Failure handling

A clip that fails to cut (bad source, FFmpeg error, failed output
verification) is recorded in the EDL and the batch continues with the
remaining clips. The process exits `1` if any clip failed, `0` if all
succeeded, `2` if the job itself is invalid (in which case nothing is cut).
A job never overwrites an earlier job directory - it gets a numbered name.

## Sequence assembly (M4)

Turn an M3 combined EDL into one ordered, playable review MP4:

```powershell
$env:PYTHONPATH = "src"
python -m video_agent.main assemble output\m3\<job-id>\edl.json --dry-run
python -m video_agent.main assemble output\m3\<job-id>\edl.json
python -m video_agent.main assemble output\m3\<job-id>\edl.json --strict
python -m video_agent.main assemble output\m3\<job-id>\edl.json --resolution 1280x720 --fps 30
```

- The EDL clip order is preserved exactly (`clip_index` order).
- Failed M3 entries are **skipped and recorded** in the report; `--strict`
  aborts instead if any entry failed.
- A successful entry whose file is missing aborts the job (never silently
  omitted).
- Every clip is probed, normalized (scale + pad, never stretched) and
  verified before concatenation; the final file is verified with FFprobe and
  only then renamed into place atomically.

### Output profile

One uniform profile for all clips: canvas = largest clip dimensions
(rounded up to even), fps = highest source fps capped at 30 (both overridable
with `--resolution` / `--fps`), H.264 via `h264_mf` at 4 Mbps
(`--video-bitrate`), AAC 128 kbps 48 kHz stereo. Clips without audio get
synchronized silence.

`h264_mf` is verified with a functional one-frame test before any work.
If it is unavailable, the tool falls back to `mpeg4` and records the change
in the console output and the report (`codec_fallback_reason`) - it never
switches silently.

### M4 output structure

```
output/m4/<job-id>/
├── review.mp4             final verified review video
└── assembly_report.json   profile, per-clip rows, skipped clips, final info
```

The report records the source EDL, requested vs assembled counts, the
normalization profile, one row per assembled clip (source path, normalized
duration, whether it had audio), skipped failed entries with reasons, and
the final output metadata (duration, resolution, codecs, size).

## Speech transcription and captions (M5b)

Local, offline speech-to-text with **faster-whisper** (`tiny.en`, CPU, int8)
and subtitle generation mapped onto the M4 assembled timeline.

### Setup

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Dependency versions are pinned in `requirements.txt`
(faster-whisper 1.2.1, ctranslate2 4.9.3, av 19.1.0, numpy 2.5.5, Pillow 13.0.0).

### Model download behaviour

The ~75 MB `tiny.en` model is **not** committed. It lives in
`models/faster-whisper` (git-ignored), or wherever `VIDEO_AGENT_MODEL_DIR`
points. If it is missing, the first run downloads it from Hugging Face; once
present it runs fully offline. Reusing an existing cache avoids downloading
it again.

### CLI

```powershell
# transcribe every clip of an M3 EDL
.venv\Scripts\python.exe -m video_agent.main transcribe output\m3\<job>\edl.json

# map the transcript onto the assembled video and write SRT + VTT
.venv\Scripts\python.exe -m video_agent.main caption output\m5b\transcripts\<job>.json --assembly-report output\m4\<job>\assembly_report.json
```

`transcribe` options: `--model tiny.en`, `--model-dir`, `--threads 2`,
`--output-dir`, `--ffmpeg/--ffprobe`.
`caption` options: `--format srt|vtt|both`, `--output-dir`.

### Output structure

```
output/m5b/
├── transcripts/<job-id>.json       per-clip records: clip_id, clip_index, source_path,
│                                   language, duration, text, segments (start/end/text/
│                                   confidence), start/end times, status, error
├── captions/<job-id>.srt           SubRip subtitles on the final timeline
├── captions/<job-id>.vtt           WebVTT subtitles on the final timeline
└── reports/<job-id>.caption.json   mapping summary: cues, dropped entries + reasons,
                                    warnings, final duration, output paths
```

### How caption timing is computed

Transcription runs on the **actual M3 clip files**, so segment times are
clip-relative and already trimmed. The M4 assembly report supplies the order
and the real normalized duration of every clip in the final video:

```
final_time = sum(normalized durations of earlier positions) + clip_relative_time
```

Cues are clamped to their clip and to the final video duration, then sorted.
Failed or missing clips are dropped **with a recorded reason**, never silently.

### Speech activity detection and quality flags (M5c)

VAD is **on by default** using the Silero VAD model bundled inside
faster-whisper (1.2 MB, loaded offline through the already-installed
onnxruntime - no download, no new dependency). It trims long silence before
Whisper runs and avoids hallucinated text on silence or music. Disable it
with `--no-vad`. If VAD cannot initialize, the job continues without it and
the reason is recorded in the transcript's `engine.vad` field; if a clip's
VAD pass fails, that clip is retried once without VAD and the fallback is
recorded in its `warnings`.

Segments are validated and annotated, never silently rewritten:

- empty text, invalid/non-positive timestamps are dropped (with warnings);
- timestamps outside the clip are clamped;
- uncertain segments are kept but flagged: `high_no_speech`,
  `low_confidence`, `high_compression`, `repeated_text`.

Flags are **indicators, not probabilities of correctness** - `avg_logprob`
and `no_speech_prob` are raw engine values, not calibrated confidence.

### Caption refinement (M5c)

Before rendering, mapped cues are refined inside their own time spans:

- long text is split into several cues proportionally within the original
  interval (never outside it);
- text is wrapped to at most 2 lines of 42 characters;
- overlaps are trimmed (or the cue dropped if nothing usable remains);
- very short cues are extended into following silence only, up to 1 s,
  never past the next cue or the final video duration.

Every change is listed under `adjustments` in the caption report. SRT and
VTT are rendered from the same refined cue list, so they always agree.

### Measured effect of VAD (same audio, tiny.en, 2 threads)

| Sample | M5b (no VAD) | M5c (VAD) |
|---|---|---|
| ~40 s padded speech | 7.94 s, 4 segments | 3.48 s, 4 segments, same text |
| 10 s silence | 2.91 s, hallucinated "You" | 0.26 s, skipped |
| 5 s music/noise | 2.99 s, junk "." segment | 0.23 s, skipped |
| Peak working set | 240.8 MB | 260.2 MB |

### CPU and memory

`tiny.en` on this laptop (i5-2540M, 2 threads): ~7× realtime, ~237 MB peak
working set. `tiny.en` is **English-focused** - it does not translate and is
weak on other languages; for multilingual speech a larger multilingual model
would be needed (slower on this CPU).

### Known limitations and troubleshooting

- Audio is decoded by FFmpeg into NumPy samples; the PyAV audio loader is not
  used (faster-whisper 1.2.1 is incompatible with av 19.1.0 there).
- Very quiet audio (peak below 0.05) is amplified automatically before
  transcription (gain capped at 60x, clipped to [-1, 1]) and the transcript
  records a warning. This is what let the quiet 4K phone footage be judged
  instead of silently skipped.
- `VIDEO_AGENT_FFPROBE_TIMEOUT` (seconds, default 120) raises the FFprobe
  timeout on a heavily loaded machine. CapCut's FFprobe build does not accept
  `-nostdin`, so it is not used.
- No voice-activity detection: music or silence may produce hallucinated text.
- Captions depend on the M4 report used. If you re-assemble the video,
  regenerate captions with the new report.
- Clips without audio are skipped and listed in the transcript with a reason.
- If `transcribe` says the model is missing: check `models/faster-whisper`
  or set `VIDEO_AGENT_MODEL_DIR`.
- The real-model integration test is opt-in:
  `$env:VIDEO_AGENT_REAL_MODEL_TEST='1'` (needs the local model, no internet).

## Editor handoff and export packaging (M6)

Package a completed transcription job into one validated editing deliverable:

```powershell
.venv\Scripts\python.exe -m video_agent.main export <m5b-job-id>
.venv\Scripts\python.exe -m video_agent.main export <m5b-job-id> --overwrite
.venv\Scripts\python.exe -m video_agent.main export <m5b-job-id> --assembly-report path\to\assembly_report.json
```

Options: `--m5-dir` (M5b root, default `output/m5b`), `--output-dir`
(export root, default `output/exports`), `--overwrite`, `--ffmpeg/--ffprobe`.

### Package layout

```
output/exports/<job-id>/
├── video/final_video.mp4
├── captions/subtitles.srt
├── captions/subtitles.vtt
├── metadata/transcript.json
├── metadata/assembly_report.json
├── metadata/edl.json
├── metadata/caption_report.json     (when available)
├── manifest.json                   (relative paths, sizes, SHA-256 per file)
└── validation_report.json          (every check and its result)
```

The package is built in a temporary folder and renamed into place only after
all checks and manifest-path verification pass. An existing export is never
replaced unless `--overwrite` is given, and validation failures leave nothing
behind.

### Validation

Video readable, video duration vs assembly metadata (tolerance 1 s or 2%),
SRT/VTT structural validity, caption end within the video duration,
transcript/assembly/EDL/caption-report JSON validity, all required files
present and every manifest path resolving. A missing optional caption report
is reported as a warning (pass `--assembly-report` explicitly).

### Supported handoff formats and editor compatibility

- **Verified by this project:** standard MP4 (H.264/AAC), SRT, WebVTT and JSON
  metadata - the export validation parses all of them.
- **Not claimed:** I have no FCP, Premiere Pro, DaVinci Resolve or CapCut
  project import test on this machine. FCPXML could be generated, but without
  an installed editor its import cannot be verified, so M6 does not ship one.
  Import the MP4 + SRT/VTT manually, or open the JSON metadata for reference.

### Known limitations

- One export per M5b job ID; use `--overwrite` to refresh it.
- The export copies the review video (not the original footage) - sources are
  only read.
- No burn-in captions yet (data only); no editor project files.

## Where results go

- Contact sheets: `output\<video name>.jpg` (a numbered name is used
  instead of ever overwriting an existing sheet).
- Manifests: `manifests\<job-id>.json`.
- Both can be redirected with `--output-dir` and `--manifest-dir`.
- `jobs/` is reserved for future batch job descriptions.

## Interpreting the manifest

```json
{
  "job_id": "20261210-132146-f5e999",
  "timestamp": "2026-12-10T13:21:48+03:00",
  "input_directory": "C:\\Videos",
  "recursive": true,
  "tools": { "ffmpeg": {"path": "...", "version": "..."}, "ffprobe": { ... } },
  "summary": { "discovered_files": 3, "successful_scans": 2, "failed_scans": 1 },
  "videos": [ { "filename": "...", "duration_seconds": 4.0, "width": 320, ...,
                "contact_sheet": "...\\out\\good_clip.jpg" } ],
  "failures": [ { "source_path": "...", "error": "..." } ]
}
```

Failed files are always listed under `failures` with their error message;
nothing is silently dropped. A video can be listed under `videos` and still
have `"contact_sheet": null` plus a `contact_sheet_error` if frames could
not be decoded.

## Testing

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

Tests that need FFmpeg are skipped (clearly reported as skipped) if no
working CapCut FFmpeg is found; they never use your real videos - synthetic
clips are generated in temporary directories.

## Known limitations

- One video at a time by design; a 2011 dual-core CPU encodes slowly.
- The CapCut FFmpeg build lacks `drawtext`/`subtitles`; timestamp labels are
  drawn with Pillow instead.
- Default Pillow bitmap font is small but legible at 100% zoom.
- No automatic deletion/retention of old sheets or manifests.
- Contact sheets are capped at 12 frames / 320 px thumbnails.
- Stream-copy cuts are keyframe-bound: start/end may be off by up to one GOP.
  Use `--mode reencode` when exact frames matter.
- The re-encode default is `h264_mf` (MediaFoundation); quality is controlled
  by a fixed 4 Mbps video bitrate, not CRF.
- Cutting is sequential and single-process; long sources take time.
- Batch clips run one after another; a job is only validated up front, not
  re-planned while running.
- The combined EDL records failures but does not retry them - re-run the
  failed clips as a new job.
- Assembly normalizes every clip (one encode per clip), so long sequences
  are slow on this CPU. One automatic retry is attempted if the
  MediaFoundation encoder crashes; a second crash aborts the job.
- The concatenated file may report a misleading `r_frame_rate` (e.g. 60)
  in FFprobe while the actual frame count/`avg_frame_rate` are correct -
  a cosmetic quirk of concat-copy, playback is unaffected.
