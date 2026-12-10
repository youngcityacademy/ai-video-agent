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
