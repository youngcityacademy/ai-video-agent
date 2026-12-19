# Contributing

Thanks for helping improve AI Video Agent.

## Setup

```powershell
git clone <repository-url>
cd AI-VIDEO-AGENT
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

FFmpeg/FFprobe are discovered from a CapCut installation by default; pass
`--ffmpeg/--ffprobe` when running commands if yours live elsewhere.

The speech model (optional) goes in `models/faster-whisper` and is never
committed.

## Guidelines

- Keep changes small and tested; do not rewrite working modules.
- Add a regression test for every bug you fix.
- Never weaken or delete an existing test to make the suite pass.
- Never add a dependency without a demonstrated need (the core is stdlib +
  NumPy + Pillow).
- Preserve the project rules: sources are read-only, outputs are never
  overwritten silently, failures are always recorded.
- Update `README.md` / `docs/PROGRESS.md` when behavior changes.

## Tests

- Unit and integration tests use the standard library `unittest`.
- Integration tests that need FFmpeg skip cleanly when it is unavailable.
- Never use personal footage as a fixture - generate synthetic media in a
  temporary directory.
- The real speech-model test is opt-in: set `VIDEO_AGENT_REAL_MODEL_TEST=1`.

## Commit messages

Follow the existing history:

- `Mx: <milestone description>` for milestone work
- `fix(<area>): <what>` for bug fixes
- `docs: <what>` for documentation-only changes

## Reporting issues

Include the command you ran, the exact error, your `doctor` output (no secrets)
and how to reproduce it with synthetic media if possible.
