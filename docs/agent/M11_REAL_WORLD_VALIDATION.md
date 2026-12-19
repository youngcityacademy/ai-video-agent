# M11 - Real-World Validation and Public Release

Validates the full M1-M10 pipeline against the owner-approved real footage and
records the CapCut draft-export verdict.

## 1. Checkpoints

| Item | Value |
|---|---|
| Starting commit | `31862f5` (verified, clean tree) |
| Ending commit | The commit containing this report (see `git log`) |
| Existing tests at start | 270 discovered: 269 passed, 1 skipped, 0 failed |

## 2. Approved footage inventory

Owner-approved source: `C:\Users\jayson\OneDrive\Desktop\VideosDropshippingDay-1`
(the folder the CapCut project "2011" references).

| File | Size | Duration | Streams |
|---|---|---|---|
| `2026-12-07 17-09-33.mp4` | 343.5 MB | 469.53 s | H.264 1280x720 30 fps, AAC 48 kHz stereo |
| `IMG_2182.MOV` | 5.8 MB | 0.87 s | HEVC 3840x2160 60 fps, AAC 44.1 kHz mono |
| `IMG_2184.MOV` | 6 608.3 MB | 1052.62 s | HEVC 3840x2160 60 fps (rotation -90), AAC 44.1 kHz mono |

SHA-256 hashes were recorded before and after the run: **all three files are
unchanged** (`output/m11_hashes_before.txt` vs `output/m11_hashes_after.txt`).
Nothing was moved, renamed or modified; all generated output lives in the
git-ignored `output/m11/`.

## 3. Pipeline execution (all exit code 0)

Executed with `video-agent`-equivalent commands from the M1-M10 implementations.
The 720p project video was processed end-to-end; the 4K clips were scanned
(metadata + contact sheets) but not decoded wholesale (see limitations).

| Stage | Command | Result | Time |
|---|---|---|---|
| M1 Scan | `scan <folder>` | 3/3 media scanned, contact sheets + manifest | 69.8 s |
| M2/M3 Batch | `batch job.json` | 3 clips (30-70 s, 150-190 s, 300-340 s), 0 failed, EDL written | 47.2 s |
| M4 Assemble | `assemble edl.json` | 3 clips -> 120.084 s review (1280x720, H.264/AAC) | 38.9 s |
| M5 Transcribe | `transcribe edl.json` | 3/3 clips, VAD on, English | 85.5 s |
| M6 Caption | `caption transcript --assembly-report` | 32 cues, 0 dropped, 0 warnings | 1.2 s |
| M7 Plan | `plan transcript` | 22 decisions, **validation passed** | 1.1 s |
| M8 Visual | `visual review.mp4` | 10 scenes, 44 dark findings, 14 freeze candidates, 16 representatives, validation passed | 8.8 s |
| M9 Analyze | `analyze review.mp4 --transcript --assembly-report` | 22 segments x 10 scenes, 57 cross-modal findings | 8.5 s |
| M10 Export | `export <job-id>` | **18/18 validation checks passed** | 1.7 s |

Total measured pipeline time: ~263 s.

## 4. Technical validation of outputs

- Review video: H.264 1280x720 @ 30 fps, 3600 frames, video 120.042 s /
  audio 120.084 s (42 ms difference - normal mux rounding), 29.29 MB.
- Export package: `export validation: status=passed checks=18 passed=18
  warnings=0 failed=0`; manifest paths and SHA-256 hashes verified by M6.
- Transcript: 3/3 clips succeeded, VAD enabled, 7/10/5 segments, 1 warning
  (timestamp clamped to the clip).
- Captions: 32 cues, max 2 wrapped lines, monotonic, all within the review
  duration; SRT and VTT agree (M6 validation re-parses both).
- Edit plan: 22 pending decisions (12 boundary reviews, 4 flagged reviews,
  2 keep-sections, 2 pause trims, 1 opening candidate, 1 transcript review);
  zero decisions were auto-approved or executed.

## 5. Quality observations (evidence-based)

- **Storefront development is present.** Representative frames from the
  M8 visual stage show screen recordings of a Shopify-style admin
  ("New arrivals", Products, collections) inside the 720p footage. An earlier
  note based on a 12-frame contact sheet said no storefront footage was
  evidenced; the denser representative-frame inspection corrects that.
- **The footage is mixed:** music/performance segments (the transcript of the
  first clip is song lyrics, tiny.en mishears some lines) plus screen
  recordings. The chat audio at ~30-70 s is mostly music.
- **Supplier research and order-flow demonstrations are not confirmed** -
  no such content was identified in the inspected frames or transcript.
- **Caption quality:** cues are readable (<= 2 lines of 42 chars) and
  correctly offset across clips, but they faithfully repeat recognition
  errors from tiny.en - captions are only as accurate as the transcript.
- **Editing coherence:** the review is three arbitrary 40 s windows, so it is
  a technical rehearsal, not a meaningful cut. The M8 plan proposes 22
  reviewable decisions but no semantic selection exists yet.
- These are subjective editing judgments and are marked as such; nothing was
  claimed to be professionally edited.

## 6. CapCut-compatible draft export - verdict: NOT ESTABLISHED

Investigation of the real draft (`com.lveditor.draft/2011`):

- `draft_content.json` is an undocumented, version-specific schema
  (`version: 360000`, `new_version: "191.0.0"`).
- A video material carries ~60 fields, a segment ~45 fields, plus separate
  material groups (canvases, speeds, sound mappings, colors...) and tracks.
- The document embeds machine-specific data (device id, hard-disk id, MAC
  addresses in the platform block), so a generated draft would not be portable
  as-is.
- Import can only be verified by opening the draft in CapCut's GUI, which is a
  supervised interactive test we cannot automate or verify here.

Generating such a file without being able to verify it would risk confusing or
corrupting the owner's project list, so no draft generator was shipped. The
validated alternatives already in the product are the M6 export package
(MP4 + SRT/VTT + metadata with hashes) and the M8 plan EDL. The exact remaining
requirement for CapCut compatibility: a supervised import test in CapCut 9.7.x
to confirm a minimal generated draft opens and renders.

## 7. Performance and resources

- Stage timings above; transcription is the dominant cost (85.5 s for 120 s
  of review audio with VAD).
- Peak memory was not re-instrumented in this run; earlier measurements on the
  same code: ~260 MB (transcription), ~39 MB (visual analysis).
- Heavy jobs were run sequentially; the 4K sources were never decoded end to
  end (their audio contains no detectable speech and 4K60 HEVC software decode
  is impractical on this CPU).

## 8. GitHub publication - BLOCKED

Verified: no git remote, `gh` CLI not installed, no `GITHUB_TOKEN` in the
environment, and the legal copyright holder has not been confirmed (the
LICENSE currently names the Git author identity `youngcityacademy`).
Publication steps that remain (owner actions):

1. Confirm the legal copyright holder for the MIT license.
2. Install and authenticate GitHub CLI (`gh auth login` - do not paste tokens
   into chat).
3. `gh repo create ai-video-agent --public --source . --remote origin`
4. `git push -u origin master`

No repository was created and nothing was pushed.

## 9. Known limitations

- `Videos\Dropshipping\Day-1` still does not exist; the OneDrive Desktop
  folder was used with explicit owner approval.
- tiny.en recognition errors on music/fast speech; no speaker diarization.
- 4K HEVC footage is only scanned, not fully processed on this hardware.
- CapCut draft import unverified (section 6).
- No semantic scene understanding - visual findings are structural only.

## 10. Recommended M12

**M12 - Semantic cut selection and CapCut handoff:** rank transcript/scene
candidates into a documentary outline (opening, background, research,
demonstrations, challenges, conclusion), generate an approved timeline, and
attempt a supervised CapCut draft import test with the owner present.

## 11. Test results

See the final report: the full suite was re-run after this documentation
change (270 tests: 269 passed, 1 opt-in skipped, 0 failed).
