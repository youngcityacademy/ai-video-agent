# Security, Privacy and Assurance

This document records the security posture of AI Video Agent. It follows the
spirit of OWASP guidance and the NIST SSDF vocabulary; it does **not** claim
any certification or formal compliance.

## Supported environment

- Windows 10/11 (tested on Windows 10 Pro 22H2), Python 3.11+ (tested 3.13.15).
- No network services are exposed; the tool is a local CLI.

## Reporting a vulnerability

Open a private advisory on GitHub or contact the maintainer directly. Do not
publish an exploit before a fix is available. No credentials are required to
use this project, so there is nothing to rotate for most reports.

## Threat model

**Assets:** user footage (private), generated artifacts (transcripts contain
speech text), the host machine and its files, the integrity of output files.

**Trust boundaries and entry points:**
1. Media files and their metadata (untrusted input, parsed by FFprobe/PyAV-free
   code paths).
2. JSON descriptors: batch jobs, EDLs, transcripts, plans, visual reports.
3. CLI arguments and paths (untrusted user input).
4. The FFmpeg/FFprobe executables discovered on disk (trusted if from CapCut
   or an administrator-controlled PATH).
5. The optional Hugging Face model download (network).

**Abuse cases and mitigations:**

| Abuse case | Mitigation |
|---|---|
| Malicious media exploits the decoder | Decoding is delegated to FFmpeg (mature, widely fuzzed); files are never executed |
| Crafted JSON triggers path traversal or huge allocations | Job IDs are pattern-validated (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`), paths are resolved explicitly, frame counts and file sizes are bounded |
| Output overwrites a user file | Every write target is computed to be free first (`unique_path`); exports need `--overwrite` |
| Tool deletes unrelated data | Deletions are limited to files/directories the tool itself created (partial outputs, its own temp dirs) |
| Command injection through filenames | All subprocesses use argument lists, never `shell=True` (verified by grep across the repo) |
| Secrets leak into logs or the repo | The project stores no credentials; secret scans cover tracked files and the full Git history |
| Private footage is published | `output/`, `models/`, media extensions and `.env` are git-ignored; no footage is tracked |
| Resource exhaustion on a weak machine | One video at a time, capped frame samples, one frame in memory, sequential encodes |

## Security controls matrix

| Control | Implementation | Evidence |
|---|---|---|
| No shell command construction | Argument-list subprocesses everywhere | `git grep shell=True` -> none; code review |
| Read-only sources | No write path targets source media | Source SHA-256 verified before/after in M7, M11 and CapCut tests |
| No silent overwrite | `unique_path` + `--overwrite` gates | Tests: duplicate export/clip/output protection |
| Atomic outputs | Temp file/dir then rename | `assembler.py`, `edit_plan.py`, `exporter.py` tests |
| Partial-file cleanup | Output removed on failure/interruption | `cutter.py`, `normalization.py`, `assembler.py`, `exporter.py` tests |
| Input validation | Schema/version checks, timestamp bounds, JSON validation | 271-test suite |
| Bounded resources | Sampling caps, timeouts, sequential processing | Configuration defaults + tests |
| Secret hygiene | No credentials stored; scans of files and history | Release audit (0 findings) |
| CI least privilege | `permissions: contents: read`, no secrets | `.github/workflows/windows-ci.yml` |
| Dependency pinning | Exact versions in `requirements.txt` | File |

## Data flow and privacy

```
media (local) -> FFmpeg/FFprobe -> reports (local output/) -> CLI display
model (optional) -> faster-whisper (local inference)
network: only the optional one-time model download (Hugging Face)
```

No footage, transcript or report is uploaded anywhere. The only external
service the software can contact is the model host during an explicit
transcription run when the local model is absent. Transcripts contain spoken
text - treat them as private user data.

## Software bill of materials (direct dependencies)

Core: `numpy 2.5.5`, `Pillow 13.0.0`.
Speech extra: `faster-whisper 1.2.1` with `ctranslate2 4.9.3`, `av 19.1.0`,
`onnxruntime 1.32.0`, `tokenizers 0.23.3`, `huggingface-hub 2.7.0`.
Development/test: Python standard library `unittest` only.
CI actions: `actions/checkout@v4`, `actions/setup-python@v5`.

## Dependency and vulnerability review

- All runtime dependencies are pinned. Automated vulnerability scanning
  (`pip-audit`, `safety`) is **not installed** in this environment; that gap is
  documented rather than hidden. The pinned versions were reviewed manually and
  no known advisory was identified. Recommended follow-up: add a non-blocking
  `pip-audit` CI job.
- `av 19.1.0` is installed but the incompatible PyAV audio loader is avoided by
  decoding through FFmpeg.

## Resource limits

- Sampling: `--max-frames` (default 120), thumbnail width, one frame in RAM.
- Timeouts: FFprobe (configurable, default 120 s), FFmpeg extraction 600 s,
  model discovery 60 s. Long encodes are intentionally unbounded (they scale
  with the user's own footage) but run sequentially and can be interrupted.
- Peak measured memory: ~260 MB transcription, ~39 MB visual analysis.

## Release and rollback procedure

1. Run the full suite (`python -m unittest discover -s tests`).
2. Compile check, CLI help/doctor, packaging install check.
3. Secret scan of tracked files and history.
4. Commit to `master`, push normally (never force-push).
5. Verify the GitHub Actions run for the pushed commit.
6. Rollback: revert the offending commit (`git revert <sha>`), push, and
   re-verify CI. No published history is rewritten.

## Incident response

1. Stop using the affected command; do not delete evidence.
2. Identify the affected version (`video_agent.__version__`, Git SHA).
3. Rotate any credential that could have been exposed (this project stores
   none, but transcripts or paths may be sensitive).
4. Report privately; a fix ships with a regression test.

## Known limitations

- No sandboxing: the tool runs with the user's privileges, like any local CLI.
- Media decoding trusts FFmpeg; a zero-day in a decoder is outside the
  project's control.
- Heuristic analysis can be wrong; findings are marked as such.
- Windows is the only supported platform; other systems are untested.
