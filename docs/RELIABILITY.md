# Reliability and Resource Management

## Measured resource use (HP EliteBook 8560p, i5-2540M, 2C/4T, 12 GB)

| Operation | Time | Peak memory |
|---|---|---|
| Transcription (120 s review, tiny.en, 2 threads) | 85.5 s | ~260 MB |
| Visual analysis (34 s footage, 1 fps sampling) | 3.5-4.3 s | 38.6 MB |
| Assembly (3 x 40 s clips) | 38.9 s | main process ~34 MB (FFmpeg children not fully counted) |
| Export packaging | 1.7 s | ~34 MB |
| Full test suite | 56-116 s | - |

## Documented limits

- **Processing is sequential**: one video, one clip, one encode at a time.
- **Sampling is bounded**: `--max-frames` (default 120), thumbnail width,
  one decoded frame in RAM.
- **Timeouts**: FFprobe 120 s (configurable via `VIDEO_AGENT_FFPROBE_TIMEOUT`),
  FFmpeg audio extraction 600 s, model discovery 60 s. Long encodes are
  intentionally unbounded - they scale with the user's own footage - but run
  sequentially and are interruptible.
- **Memory**: audio is held as 16 kHz mono float32 (64 KB per second; a 1-hour
  clip is ~230 MB), never a whole video.

## Failure behaviour

- A failing clip never aborts a batch: it is recorded and the rest continues.
- Partial output files are deleted on FFmpeg failure or interruption.
- Assembly and export build into a temporary location and rename into place
  only after verification.
- Interrupted plans (`RUNNING` steps) are treated as uncertain: they become
  `BLOCKED`, never retried automatically.
- The MediaFoundation encoder can crash on this GPU; one retry with identical
  settings is allowed, then the job fails loudly.

## Repeated runs

Every output is collision-safe (`unique_path`), so repeated runs create
numbered variants instead of overwriting. Temporary frame folders are removed
in `finally` blocks; the tests assert cleanup.

## Known resource risks

- Concurrent heavy jobs on 2 cores caused a real FFprobe timeout; run jobs
  sequentially (documented in the M11 report).
- 4K HEVC 60 fps footage is impractical for full visual analysis here; scan
  and bounded sampling only.
