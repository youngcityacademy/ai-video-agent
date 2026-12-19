# Test Strategy

## Levels

| Level | What | Where | Runs by default |
|---|---|---|---|
| Unit | Pure logic: parsers, validators, planners, policies | `tests/test_*.py` | Yes |
| Integration | Real FFmpeg on synthetic media in temp folders | same files (`SkipTest` without FFmpeg) | Yes when FFmpeg is found |
| CLI | `main([...])` end-to-end commands | same files | Yes |
| Real model | faster-whisper `tiny.en` on SAPI speech | `test_transcription.RealModelTests` | **No - opt-in** via `VIDEO_AGENT_REAL_MODEL_TEST=1` |
| Static | Ruff, mypy, compileall | CI `quality` job | Yes (CI) |
| Dependency | pip-audit + SBOM | CI advisory job | Yes (advisory) |

## Commands

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m compileall -q src tests
```

## Rules

- Never use personal footage as a fixture; generate synthetic media in a
  temporary directory.
- Never delete or weaken a test to get a green run.
- Mock only external inference (the speech engine), never the behavior under
  test.
- Any new skip must state its reason in the test output.

## Current result (measured 2026-12-19)

```
Ran 271 tests ... OK (skipped=1)
```

## Requirements-to-test traceability matrix

| ID | Requirement | Expected behaviour | Test(s) | Type | Status | Limitation |
|---|---|---|---|---|---|---|
| R1 | Media discovery | Only supported extensions, case-insensitive, recursive option | `test_media_scanner.DiscoveryTests` | Unit | Verified | - |
| R2 | Metadata extraction | Duration/size/codec/audio from FFprobe; corrupt files rejected | `test_media_scanner.ProbeTests` | Integration | Verified | - |
| R3 | Contact sheets | One labelled sheet per video, never overwritten | `test_contact_sheets.ContactSheetTests` | Integration | Verified | - |
| R4 | Clip cutting | Copy/re-encode, unique outputs, verified, sources untouched | `test_cutter.CutterTests` | Integration | Verified | Copy cuts are keyframe-bound |
| R5 | Batch jobs | Whole-job validation, failures preserved in the EDL | `test_batch`, `test_batch_runner` | Unit/Integration | Verified | - |
| R6 | Assembly | Ordered concat, uniform profile, silent audio, atomic finalize | `test_assembler.AssemblerTests` | Integration | Verified | One encode per clip |
| R7 | Transcription | VAD, validated segments, flags, per-clip status | `test_transcription` | Unit/Integration | Verified | tiny.en accuracy |
| R8 | Real speech model | Transcribes SAPI speech with the local model | `test_transcription.RealModelTests` | Real model | Opt-in (skipped by default) | Needs local model |
| R9 | Captions | SRT/VTT equal, clamped, readable, adjustments recorded | `test_captions` | Unit | Verified | - |
| R10 | Plan approvals | Pending by default; only approved decisions change the timeline | `test_edit_plan.ApprovalTests` | Unit | Verified | - |
| R11 | Visual analysis | Scenes, black/dark intervals, freeze evidence rules | `test_visual_analysis` | Integration | Verified | Sampling interval precision |
| R12 | Report schemas | Versioned, validated, round-trip, deterministic | `test_visual_report`, `test_manifest` | Unit | Verified | Processing times vary |
| R13 | M8/M9 integration | Cross-modal findings; M8 plans untouched | `test_visual_integration` | Unit/CLI | Verified | Alignment without assembly report is an estimate |
| R14 | Export package | 18 validation checks, manifest hashes, no overwrite | `test_exporter` | Integration | Verified | - |
| R15 | Static quality | Ruff and mypy clean | CI `quality` job | Static | Verified locally; CI pending next push | - |
| R16 | Dependency safety | No known vulnerabilities; SBOM reproducible | pip-audit + cyclonedx | Advisory | Verified locally (0 findings) | External advisory DB |

Status vocabulary: Verified = a test ran successfully on this machine;
Opt-in = exists but skipped by default; Advisory = informative, not a gate.
