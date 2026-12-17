# CapCut 2011 Real-World Test

Real-world validation of AI-VIDEO-AGENT (M1-M9, starting commit `90cad4d`)
against the user's existing CapCut project.

## 1. Project inventory

| Item | Value |
|---|---|
| Project | `%LOCALAPPDATA%\CapCut\User Data\Projects\com.lveditor.draft\2011` |
| Draft name / ID | "2011" / `A21E0691-2283-4a93-911A-E5121432C70A` |
| Created / last edited | 2026-12-08 / 2026-12-10 |
| Real editing time (CapCut) | 16 630 s (~4.6 h) |
| Timeline duration | 1 081.73 s (18 min 2 s) |
| Canvas | 1920x1440, 4:3 |
| Timeline materials on disk | ~7.29 GB |
| Draft files | `draft_content.json` (identical to `.bak` and the `Timelines/...` copy), `draft_meta_info.json`, settings, cover |
| Media stored inside project | none (CapCut references external files only) |

All CapCut files were only read; their timestamps still predate this session
(Dec 10 vs Dec 17), and the draft hash was recorded (`634427F0DAC4DA28...`).

## 2. Media inventory

| Media | Size | Duration | Streams | Status |
|---|---|---|---|---|
| `Videos\2026-12-07 17-09-33.mp4` | 343.5 MB | 469.5 s | H.264 1280x720 30 fps, AAC 48 kHz stereo | referenced, exists |
| `OneDrive\Desktop\VideosDropshippingDay-1\IMG_2184.MOV` | 6 608.3 MB | 1 052.6 s | HEVC 3840x2160 60 fps (rotation -90), AAC 44.1 kHz mono | referenced, exists |
| `IMG_2182.MOV` (same folder + `Videos`) | 5.8 MB | - | - | not referenced by the draft |

SHA-256 hashes were recorded before processing and verified unchanged after.

## 3. Timeline understanding

Two video tracks, one segment each (speed 1.0):

- Track 0: `2026-12-07 17-09-33.mp4`, timeline `0.00-439.70 s`, source start `29.83 s`.
- Track 1: `IMG_2184.MOV`, timeline `29.10-1081.73 s`, source start `0.00 s`.

So the 18-minute project is mostly the 4K phone video, with the 720p clip
overlaid at the start. Duration in the draft matches the sum
(1 081.73 s). `draft_content.json`, its `.bak` and the `Timelines` copy are
identical - no conflicting drafts.

## 4. Missing and orphaned assets

- Missing media: **none** (both referenced files exist).
- Orphaned assets: the historical `IMG_2187[1].MOV` was **not found anywhere**
  searched (Videos, OneDrive Desktop, Downloads) - the note is unverified.
- Unreferenced asset: `IMG_2182.MOV` exists but is not used by the draft.

## 5. Visual-analysis results (M9)

`2026-12-07 17-09-33.mp4` analysed read-only at 4 s intervals (117 sampled frames):

- 20 scenes, 4 accepted boundaries out of 9 candidates, no complete-black
  interval claimed (39 dark-questionable entries at low confidence, 3 near
  black), 10 freeze candidates, 31 representative frames, 37 continuity
  findings, validation passed.
- Contact sheets and representative frames were inspected: the footage is a
  performance/music video of a person rapping; warm, dim lighting.
- `IMG_2184.MOV` is 4K HEVC 60 fps - full visual analysis is not practical on
  this laptop; the contact sheet shows dim, handheld personal footage.

## 6. Transcription results

`2026-12-07 17-09-33.mp4` (469.5 s) via M3/M5, tiny.en, VAD on:

- 1 clip transcribed, 80 segments, English.
- The transcript is **song lyrics / rap performance** (e.g. "Stay down till
  you come up"), not documentary narration.
- 4K clip (`IMG_2184.MOV`, 17.5 min): audio is extremely quiet
  (mean -49.2 dB, max -10.5 dB). The first pass was skipped by VAD
  ("No speech detected"). An audio-normalized re-run (`loudnorm`, mean raised
  to -19.2 dB, peaks now clipping at 0 dB) was **also** skipped by VAD - so
  the recording contains no detectable speech even after amplification.
  A direct Silero VAD probe across the whole clip was run to confirm this.
- Short review sequence (3 selected 40 s clips from the 720p timeline):
  assembled to a 120.08 s review, captions generated (32 cues, 0 dropped,
  0 warnings), and exported with **18/18 validation checks passed**.

Honest note: tiny.en mis-hears some fast or musical speech; the M8 plan flags
repetition but cannot correct recognition errors.

## 7. Documentary storyline (evidence-based)

What the evidence actually shows so far:

- The 720p timeline content is a music performance video, and the 4K clip is
  dim handheld personal footage - **no storefront, product or supplier
  footage has been evidenced** in the inspected material.
- Therefore "storefront development", "product and supplier research" and
  "order-flow demonstrations" **cannot be confirmed** and are not claimed.
- The CapCut project is a real 18-minute working draft (4.6 h of editing),
  so the material is meaningful to the user even though it is not yet a
  documentary about dropshipping.

## 8. Proposed editing timeline (M8/M9 evidence)

M8 produced 96 pending decisions from the 720p transcript
(75 boundary reviews, 8 repetition reviews, 5 keep-sections, 5 split points,
2 flagged reviews, 1 opening candidate; 0 pause trims). M9 found 20 visual
scenes; the combined M8/M9 report associates 80 transcript segments across
those scenes, with 18 speech-across-cut and 7 cut-near-sentence findings.

A proposed documentary structure cannot be grounded in the current evidence:
the footage is a performance video, not dropshipping documentary material.
When Day-1 footage is available, the recommended structure is:

1. Opening - first clear sentence boundary (M8 `opening_candidate`).
2. Background - keep-sections around key phrases.
3. Research/development - segments flagged by M8/M9 as speech in stable scenes.
4. Demonstrations - scene-aligned speech (cuts near sentence boundaries).
5. Challenges - segments with high repetition or flagged confidence for review.
6. Conclusion - final sentence boundary.

All such decisions stay `pending` until reviewed with
`plan --review` / `plan --approve`.

## 9. M1-M9 capabilities successfully tested

M1 scan (3 media, contact sheets, manifest) - M3 batch (full-length and
selected clips, combined EDL) - M4 assembly (3 clips to a 120 s review) -
M5 transcription (VAD, per-clip records, captions) - M8 planning
(normalization, analysis, decisions, strict approval) - M9 visual analysis
(scenes, dark intervals, freeze candidates, representatives, continuity) -
combined M8/M9 analysis - M6 export (18/18 validation checks).

## 10. Failures and limitations

- `Videos\Dropshipping\Day-1` still does not exist; the CapCut project's
  media lives on the OneDrive Desktop.
- The 4K source is 6.6 GB HEVC 4K60 - full visual analysis is impractical
  here; analysis was bounded.
- 4K audio is extremely quiet; VAD skipped it until loudness normalization.
- M8 defect found: zero-gap "potential sentence boundary" decisions have
  zero-length ranges, so M8's own validator marks the plan as failed
  (`5.4-5.4 is empty or negative`). Documented, not fixed in this test.
- Concurrent heavy jobs on this 2-core laptop caused an FFprobe timeout
  during assembly even though the file is valid (0.97 s when probed later) -
  an operational finding: run heavy pipeline jobs sequentially.
- **Bug found and fixed:** M4 assembly failed with "Concat failed: Error
  opening input files" whenever `--output-dir` was a *relative* path, because
  the concat list then held paths relative to the project root while FFmpeg
  resolves them against the concat file's folder. Fixed in `assembler.py`
  (resolve the output root to an absolute path) with a regression test;
  the review chain then assembled, captioned and exported successfully.
- **UX finding (documented, not fixed):** a stale caption report from a failed
  attempt shadows a newer `_1` report during export; passing
  `--assembly-report` explicitly avoids it.
- tiny.en recognition errors on fast/musical speech are visible and not
  always flagged.

## 11. Original-file integrity checks

- Both CapCut media files: SHA-256 identical before/after.
- CapCut project files: never written; timestamps unchanged.
- M8 plan documents: not modified by M9 or the combined analysis.

## 12. Recommended next milestone

M10: make the pipeline robust under real-world conditions - (a) fix the M8
zero-length boundary decision/validator inconsistency, (b) add loudness
normalization before VAD in M5, (c) add explicit `-nostdin` and a
contention-aware timeout to FFprobe calls, and (d) provide a CapCut draft
export once the Day-1 footage is available.
