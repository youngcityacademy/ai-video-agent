"""Tests for visual inspection, sampling, scenes, black, freeze, reps, continuity."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.visual_analysis import (  # noqa: E402
    VisualAnalysisError,
    analyze_video,
    detect_black_intervals,
    detect_freeze_candidates,
    detect_scenes,
    histogram_distance,
    inspect_video,
    sample_frames,
)


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _encode(ffmpeg: Path, destination: Path, lavfi_input: str, *, audio: bool = False) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", lavfi_input,
    ]
    if audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    command += ["-c:v", "mpeg4"]
    command += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    command += [str(destination)]
    subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)


def _concat(ffmpeg: Path, parts: list[Path], destination: Path, root: Path) -> None:
    listing = root / "concat.txt"
    listing.write_text(
        "\n".join(f"file '{part.as_posix()}'" for part in parts), encoding="utf-8"
    )
    subprocess.run(
        [
            str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(listing),
            "-c", "copy", str(destination),
        ],
        capture_output=True, text=True, timeout=180, check=True,
    )


class VisualAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        media = cls.root / "media"
        red = media / "red.mp4"
        blue = media / "blue.mp4"
        _encode(cls.tools.ffmpeg, red, "color=c=red:size=320x240:rate=10:duration=2")
        _encode(cls.tools.ffmpeg, blue, "color=c=blue:size=320x240:rate=10:duration=2")
        cls.transition = cls.root / "transition.mp4"
        _concat(cls.tools.ffmpeg, [red, blue], cls.transition, cls.root)
        cls.black = cls.root / "black.mp4"
        _encode(cls.tools.ffmpeg, cls.black, "color=c=black:size=320x240:rate=10:duration=3")
        cls.static = cls.root / "static.mp4"
        _encode(cls.tools.ffmpeg, cls.static, "color=c=gray:size=320x240:rate=10:duration=3")
        cls.moving = cls.root / "moving.mp4"
        _encode(cls.tools.ffmpeg, cls.moving, "testsrc=size=320x240:rate=10:duration=3")
        cls.with_audio = cls.root / "audio.mp4"
        _encode(cls.tools.ffmpeg, cls.with_audio, "testsrc=size=320x240:rate=10:duration=2", audio=True)
        cls.dark = cls.root / "dark.mp4"
        _encode(cls.tools.ffmpeg, cls.dark, "color=c=0x282828:size=320x240:rate=10:duration=2")
        cls.corrupt = cls.root / "corrupt.mp4"
        cls.corrupt.write_bytes(b"not a video")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def _sample(self, video: Path, name: str, **kwargs):
        work = self.root / f"work_{name}"
        media = inspect_video(self.tools.ffprobe, video)
        frames, warnings = sample_frames(
            self.tools, media, work,
            interval=kwargs.get("interval", 0.5),
            max_frames=kwargs.get("max_frames", 60),
            thumb_width=160,
        )
        return media, frames, warnings

    # -- inspection -------------------------------------------------------

    def test_inspect_valid_video(self) -> None:
        media = inspect_video(self.tools.ffprobe, self.moving)
        self.assertEqual((media.width, media.height), (320, 240))
        self.assertAlmostEqual(media.duration, 3.0, delta=0.3)
        self.assertEqual(media.frame_rate, 10.0)
        self.assertFalse(media.variable_frame_rate)
        self.assertFalse(media.has_audio)
        self.assertIsNone(media.audio_codec)
        self.assertEqual(media.rotation, 0)

    def test_inspect_video_with_audio(self) -> None:
        media = inspect_video(self.tools.ffprobe, self.with_audio)
        self.assertTrue(media.has_audio)
        self.assertEqual(media.audio_codec, "aac")

    def test_inspect_missing_corrupt_and_empty(self) -> None:
        with self.assertRaises(VisualAnalysisError):
            inspect_video(self.tools.ffprobe, self.root / "absent.mp4")
        with self.assertRaises(VisualAnalysisError):
            inspect_video(self.tools.ffprobe, self.corrupt)
        empty = self.root / "empty.mp4"
        empty.write_bytes(b"")
        with self.assertRaises(VisualAnalysisError):
            inspect_video(self.tools.ffprobe, empty)

    # -- sampling ---------------------------------------------------------

    def test_sampled_timestamps_are_bounded_and_ordered(self) -> None:
        media, frames, _warnings = self._sample(self.moving, "timestamps")
        self.assertTrue(frames)
        stamps = [frame.timestamp for frame in frames]
        self.assertEqual(stamps, sorted(stamps))
        self.assertTrue(all(0 <= stamp <= media.duration for stamp in stamps))
        self.assertTrue(all(Path(frame.path).is_file() for frame in frames))

    def test_max_frames_and_interval(self) -> None:
        _, dense, _ = self._sample(self.moving, "dense", interval=0.25)
        _, sparse, _ = self._sample(self.moving, "sparse", interval=1.5)
        _, capped, _ = self._sample(self.moving, "capped", interval=0.25, max_frames=3)
        self.assertGreater(len(dense), len(sparse))
        self.assertEqual(len(capped), 3)

    def test_invalid_interval_rejected(self) -> None:
        media = inspect_video(self.tools.ffprobe, self.moving)
        with self.assertRaises(VisualAnalysisError):
            sample_frames(self.tools, media, self.root / "bad", interval=0, max_frames=5, thumb_width=160)

    # -- scenes -----------------------------------------------------------

    def test_scene_transition_detected(self) -> None:
        media, frames, _ = self._sample(self.transition, "scene_yes")
        result = detect_scenes(frames, media.duration, threshold=0.2, min_scene=0.5)
        accepted = [b for b in result["boundaries"] if b["accepted"]]
        self.assertTrue(accepted)
        self.assertAlmostEqual(accepted[0]["timestamp"], 2.0, delta=1.0)
        self.assertGreaterEqual(len(result["scenes"]), 2)

    def test_no_transition_in_static_video(self) -> None:
        media, frames, _ = self._sample(self.static, "scene_no")
        result = detect_scenes(frames, media.duration, threshold=0.2, min_scene=0.5)
        self.assertEqual([b for b in result["boundaries"] if b["accepted"]], [])
        self.assertEqual(len(result["scenes"]), 1)

    def test_threshold_changes_result(self) -> None:
        media, frames, _ = self._sample(self.transition, "scene_threshold")
        high = detect_scenes(frames, media.duration, threshold=0.99, min_scene=0.5)
        low = detect_scenes(frames, media.duration, threshold=0.05, min_scene=0.5)
        self.assertFalse([b for b in high["boundaries"] if b["accepted"]])
        self.assertTrue([b for b in low["boundaries"] if b["accepted"]])

    def test_minimum_scene_duration_rejects_boundary(self) -> None:
        media, frames, _ = self._sample(self.transition, "scene_min")
        result = detect_scenes(frames, media.duration, threshold=0.05, min_scene=999)
        self.assertFalse([b for b in result["boundaries"] if b["accepted"]])

    def test_scene_boundaries_are_validated_shape(self) -> None:
        media, frames, _ = self._sample(self.transition, "scene_shape")
        result = detect_scenes(frames, media.duration, threshold=0.2, min_scene=0.5)
        for scene in result["scenes"]:
            self.assertLess(scene["start"], scene["end"])
            self.assertLessEqual(scene["end"], media.duration + 0.5)
        for boundary in result["boundaries"]:
            self.assertIn(
                boundary["classification"],
                {"strong", "moderate", "weak", "uncertain"},
            )

    # -- black frames -----------------------------------------------------

    def test_black_video_produces_high_confidence_finding(self) -> None:
        media, frames, _ = self._sample(self.black, "black")
        findings = detect_black_intervals(
            frames, media.duration, interval=0.5, black_threshold=24, dark_review=48
        )
        self.assertTrue(findings)
        self.assertEqual(findings[0]["classification"], "complete_black")
        self.assertEqual(findings[0]["confidence"], "high")
        self.assertAlmostEqual(findings[0]["duration"], 3.0, delta=1.0)

    def test_dark_scene_is_questionable_not_black(self) -> None:
        media, frames, _ = self._sample(self.dark, "dark")
        findings = detect_black_intervals(
            frames, media.duration, interval=0.5, black_threshold=24, dark_review=48
        )
        self.assertTrue(findings)
        self.assertEqual(findings[0]["classification"], "dark_questionable")
        self.assertEqual(findings[0]["confidence"], "low")
        self.assertEqual(findings[0]["extent"], "brief")

    def test_no_black_findings_in_normal_video(self) -> None:
        media, frames, _ = self._sample(self.moving, "not_black")
        findings = detect_black_intervals(
            frames, media.duration, interval=0.5, black_threshold=24, dark_review=48
        )
        self.assertEqual(findings, [])

    # -- freeze -----------------------------------------------------------

    def test_static_video_is_a_freeze_candidate(self) -> None:
        _media, frames, _ = self._sample(self.static, "freeze_static")
        findings, _warnings = detect_freeze_candidates(
            frames, 3.0, freeze_diff=1.5, freeze_min=2.0
        )
        self.assertTrue(findings)
        self.assertIn(
            findings[0]["classification"], {"possible_freeze", "extended_static_shot"}
        )
        self.assertEqual(findings[0]["confidence"], "low")

    def test_moving_video_is_not_frozen(self) -> None:
        _media, frames, _ = self._sample(self.moving, "freeze_moving")
        findings, _warnings = detect_freeze_candidates(
            frames, 3.0, freeze_diff=1.5, freeze_min=2.0
        )
        self.assertEqual(findings, [])

    def test_two_similar_frames_are_insufficient_evidence(self) -> None:
        _media, frames, _ = self._sample(self.static, "freeze_sparse", interval=2.0)
        findings, warnings = detect_freeze_candidates(
            frames, 3.0, freeze_diff=1.5, freeze_min=2.0
        )
        self.assertEqual(findings, [])
        self.assertTrue(any("not enough evidence" in warning for warning in warnings))

    # -- representatives and continuity -----------------------------------

    def test_representatives_are_persisted_and_explained(self) -> None:
        media, frames, _ = self._sample(self.transition, "reps")
        scenes = detect_scenes(frames, media.duration, threshold=0.2, min_scene=0.5)["scenes"]
        from video_agent.visual_analysis import select_representatives

        chosen = select_representatives(
            frames, scenes, max_per_scene=2, persistent_dir=self.root / "reps_out"
        )
        self.assertTrue(chosen)
        for entry in chosen:
            self.assertTrue(Path(entry["path"]).is_file())
            self.assertTrue(entry["reason"])
            scene = next(s for s in scenes if s["scene_index"] == entry["scene_index"])
            self.assertTrue(scene["start"] <= entry["timestamp"] <= scene["end"] + 1)
        per_scene: dict[int, int] = {}
        for entry in chosen:
            per_scene[entry["scene_index"]] = per_scene.get(entry["scene_index"], 0) + 1
        self.assertTrue(all(count <= 2 for count in per_scene.values()))

    def test_continuity_reports_transition(self) -> None:
        media, frames, _ = self._sample(self.transition, "continuity")
        scenes = detect_scenes(frames, media.duration, threshold=0.2, min_scene=0.5)["scenes"]
        from video_agent.visual_analysis import analyze_continuity

        findings = analyze_continuity(frames, scenes)
        self.assertTrue(findings)
        categories = {finding["category"] for finding in findings}
        self.assertTrue(
            categories & {"strong_discontinuity", "large_brightness_change", "similar_adjacent_scenes"}
        )
        for finding in findings:
            self.assertIn(finding["confidence"], {"high", "medium", "low"})

    def test_histogram_distance_is_bounded(self) -> None:
        self.assertEqual(histogram_distance((1.0, 0.0), (1.0, 0.0)), 0.0)
        self.assertEqual(histogram_distance((1.0, 0.0), (0.0, 1.0)), 1.0)

    # -- full run ---------------------------------------------------------

    def test_analyze_video_end_to_end_and_cleanup(self) -> None:
        work = self.root / "full_run"
        result = analyze_video(
            self.tools, self.transition, work,
            interval=0.5, max_frames=30, thumb_width=160,
        )
        self.assertEqual(result["media"]["width"], 320)
        self.assertGreaterEqual(len(result["scenes"]), 2)
        self.assertTrue(result["representative_frames"])
        self.assertFalse((work / "tmp_frames").exists())
        self.assertTrue((work / "frames").is_dir())
        self.assertIn("inspection_seconds", result["processing"])

    def test_unicode_and_space_path(self) -> None:
        target = self.root / "vidéo tëst" / "space clip.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.moving.read_bytes())
        result = analyze_video(
            self.tools, target, self.root / "unicode_work",
            interval=1.0, max_frames=10, thumb_width=160,
        )
        self.assertIn("vidéo tëst", result["source"]["path"])
        self.assertTrue(result["representative_frames"])


if __name__ == "__main__":
    unittest.main()
