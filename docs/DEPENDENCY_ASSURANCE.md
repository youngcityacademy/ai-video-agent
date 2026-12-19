# Dependency Assurance

## Policy

- Every runtime dependency is pinned to an exact version in
  `requirements.txt`; core dependencies are also declared in `pyproject.toml`.
- New dependencies require a demonstrated need (the core is standard library +
  NumPy + Pillow; the speech engine is an optional extra).
- The SBOM is regenerated from `requirements.txt`, so it always mirrors what is
  installed for the full feature set.

## Software bill of materials

Generated with CycloneDX (`cyclonedx-bom 9.0.2`):

```
python -m cyclonedx_py requirements requirements.txt --output-file docs/sbom.cdx.json
```

- Location: [`docs/sbom.cdx.json`](sbom.cdx.json)
- Format: CycloneDX 1.6 JSON
- Components: 8 direct dependencies

| Component | Version | Role |
|---|---|---|
| faster-whisper | 1.2.1 | Speech transcription engine (optional extra) |
| ctranslate2 | 4.9.3 | faster-whisper inference backend |
| av | 19.1.0 | Present but the incompatible audio loader is not used |
| onnxruntime | 1.32.0 | Silero VAD inference |
| tokenizers | 0.23.3 | faster-whisper dependency |
| huggingface-hub | 2.7.0 | Model download/cache |
| numpy | 2.5.5 | Frame and audio arrays |
| Pillow | 13.0.0 | Contact sheets, representative frames |

External non-Python tools: FFmpeg/FFprobe (user-provided, discovered from
CapCut or PATH). CI actions: `actions/checkout@11d5960…` (v4),
`actions/setup-python@a26af69…` (v5), both pinned to immutable commit SHAs.

## Vulnerability review (measured 2026-12-19)

```
python -m pip_audit -r requirements.txt
No known vulnerabilities found
```

`pip-audit 2.10.1` checked the pinned set against the public advisory database.

## Model and external-asset risk

- The only downloaded asset is the Whisper model (~75 MB) from Hugging Face,
  fetched by `huggingface-hub` when the local cache is missing.
- The model is data loaded by ctranslate2 - it is never executed as code.
- Downloads happen only during an explicit transcription run; all tests use
  the local cache or skip the real-model test.
- Models live in `models/` (git-ignored) and are never committed.

## CI

- The Windows test and quality jobs are **mandatory release gates**.
- The dependency-audit + SBOM job is **advisory** (`continue-on-error`): its
  result depends on an external advisory service and must never block a build,
  but its outcome stays visible in the run summary.
- No vulnerability is suppressed. If the audit ever reports one, it must be
  fixed or documented with an expiry date in this file.
