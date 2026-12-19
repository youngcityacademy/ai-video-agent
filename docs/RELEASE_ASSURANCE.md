# Release Assurance

Lifecycle review of the AI Video Agent. "Tested" means it actually ran on this
machine; everything else is stated as untested.

## Installation

- **Tested:** `python -m venv .venv`, `pip install -r requirements.txt`,
  `pip install -e .`, then `video-agent --help` and `video-agent doctor`.
- **Not tested:** a completely fresh Windows machine with no Python or
  CapCut installed. The documented prerequisites are Python 3.11+, FFmpeg
  (CapCut or PATH) and the optional speech extra.

## First launch and configuration

- `video-agent doctor` reports Python, FFmpeg/FFprobe, Pillow, NumPy and the
  output directory. Tested.
- Defaults are safe: no credentials exist, output goes to the git-ignored
  `output/`, and nothing is overwritten without a flag.
- Environment variables: `VIDEO_AGENT_MODEL_DIR`, `VIDEO_AGENT_FFPROBE_TIMEOUT`
  (see `.env.example`; the app reads the process environment, not `.env`).

## Model setup

- The `tiny.en` model (~75 MB) is optional and only needed for transcription.
- It is cached in `models/faster-whisper` (git-ignored), loaded offline
  (verified with `HF_HUB_OFFLINE=1`), and downloaded from Hugging Face only if
  missing during an explicit transcription run.

## Normal processing

All M1-M10 commands were exercised on real and synthetic footage (see
`docs/PROGRESS.md`, `docs/agent/CAPCUT_2011_REAL_WORLD_TEST.md` and
`docs/agent/M11_REAL_WORLD_VALIDATION.md`).

## Error handling and recovery

- Missing FFmpeg, unreadable media, malformed JSON and missing files produce
  clear errors with exit code 2; partial work is removed.
- Interrupted operations leave no misleading outputs: writes are temp-then-
  rename and partial files are deleted.
- Recovery = re-running the command; existing outputs are never overwritten.

## Upgrade

```powershell
git pull
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install -e .
```

Untested on a clean machine, but no user data lives in the installation
directory (`output/` and `models/` are separate), so upgrading cannot delete
user data.

## Uninstallation

Delete the project folder (or just `.venv/`). Nothing was installed
system-wide: no registry changes, no PATH changes, no services.

## Release procedure

1. Full suite, Ruff, mypy, compileall, CLI smoke tests.
2. Commit with a meaningful message; push normally (owner approval required).
3. Confirm the GitHub Actions run for the pushed commit is green.
4. Reports/SBOM regenerated when dependencies change.

## Rollback

- `git revert <sha>` then push normally - published history is never rewritten.
- Exports and output artifacts are additive and version-numbered, so a rollback
  never destroys previous results.

## Current gaps

- Clean-machine install is untested (documented).
- The new CI jobs are validated locally (YAML + the same commands) but their
  GitHub runs are pending the next approved push.
