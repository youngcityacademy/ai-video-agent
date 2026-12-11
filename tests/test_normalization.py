"""Tests for profile selection, encoder checks and clip normalization."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.media_scanner import MediaInfo, probe_media  # noqa: E402
from video_agent.normalization import (  # noqa: E402
    NormalizationError,
    build_target_profile,
    choose_encoder,
    normalize_clip,
    parse_resolution,
    validate_bitrate,
    verify_encoder,
)


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


def _info(width: int | None, height: int | None, fps: float | None, audio: str | None = "aac") -> MediaInfo:
    return MediaInfo(
        source_path="x.mp4", filename="x.mp4", extension=".mp4", size_bytes=1,
        duration_seconds=4.0, width=width, height=height, video_codec="mpeg4",
        frame_rate=fps, pixel_format="yuv420p", video_bitrate=1000,
        audio_codec=audio, audio_sample_rate=44100 if audio else None,
        audio_channels=1 if audio else None,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _make_video(ffmpeg: Path, destination: Path, *, duration: int = 3, audio: bool = True) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    command += ["-c:v", "mpeg4"]
    command += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    command += [str(destination)]
    try:
        subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest(f"Could not synthesise a test video: {exc}") from None


class ProfileTests(unittest.TestCase):
    def test_parse_resolution(self) -> None:
        self.assertEqual(parse_resolution("320x240"), (320, 240))
        self.assertEqual(parse_resolution("1920X1080"), (1920, 1080))
        for bad in ("321x240", "abc", "320", "0x240"):
            with self.subTest(value=bad), self.assertRaises(NormalizationError):
                parse_resolution(bad)

    def test_bitrate_validation(self) -> None:
        self.assertEqual(validate_bitrate("4M"), "4M")
        self.assertEqual(validate_bitrate("2500k"), "2500k")
        for bad in ("fast", "4 MB", "-1M"):
            with self.subTest(value=bad), self.assertRaises(NormalizationError):
                validate_bitrate(bad)

    def test_default_profile_uses_largest_even_dimensions_and_caps_fps(self) -> None:
        profile = build_target_profile(
            [_info(321, 241, 24.0), _info(640, 360, 60.0), _info(None, None, None)]
        )
        self.assertEqual((profile.width, profile.height), (640, 360))
        self.assertEqual(profile.fps, 30.0)

    def test_default_profile_rounds_up_odd_dimensions(self) -> None:
        profile = build_target_profile([_info(321, 241, 24.0)])
        self.assertEqual((profile.width, profile.height), (322, 242))
        self.assertEqual(profile.fps, 24.0)

    def test_overrides_are_honoured(self) -> None:
        profile = build_target_profile(
            [_info(320, 240, 10.0)], resolution="1280x720", fps=25, video_bitrate="2M"
        )
        self.assertEqual((profile.width, profile.height, profile.fps), (1280, 720, 25.0))
        self.assertEqual(profile.video_bitrate, "2M")

    def test_invalid_fps_rejected(self) -> None:
        for bad in (0, -1, 500):
            with self.subTest(fps=bad), self.assertRaises(NormalizationError):
                build_target_profile([_info(320, 240, 10.0)], fps=bad)

    def test_no_dimensions_available(self) -> None:
        with self.assertRaises(NormalizationError):
            build_target_profile([_info(None, None, None)])


class EncoderTests(unittest.TestCase):
    def test_h264_mf_is_verified_on_this_machine(self) -> None:
        tools = _tools()
        self.assertTrue(verify_encoder(tools.ffmpeg, "h264_mf"))

    def test_unknown_encoder_rejected(self) -> None:
        tools = _tools()
        self.assertFalse(verify_encoder(tools.ffmpeg, "definitely_not_an_encoder"))

    def test_choose_encoder_falls_back_loudly(self) -> None:
        tools = _tools()
        codec, reason = choose_encoder(tools.ffmpeg, preferred="definitely_not_an_encoder")
        self.assertEqual(codec, "mpeg4")
        self.assertIn("unavailable", reason or "")


class NormalizeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.video = cls.root / "with audio.mp4"
        cls.silent = cls.root / "silent.mp4"
        _make_video(cls.tools.ffmpeg, cls.video)
        _make_video(cls.tools.ffmpeg, cls.silent, audio=False)
        cls.output = cls.root / "out"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def _target(self):
        return build_target_profile(
            [_info(320, 240, 10.0)], resolution="480x270", fps=15
        )

    def test_normalizes_to_target_and_keeps_audio(self) -> None:
        result = normalize_clip(
            self.tools, self.video, self.output / "a.mp4", self._target()
        )
        info = probe_media(self.tools.ffprobe, result.output)
        self.assertEqual((info.width, info.height), (480, 270))
        self.assertTrue(result.has_audio)
        self.assertEqual(info.audio_codec, "aac")

    def test_silent_clip_gets_synchronized_silence(self) -> None:
        result = normalize_clip(
            self.tools, self.silent, self.output / "b.mp4", self._target()
        )
        info = probe_media(self.tools.ffprobe, result.output)
        self.assertFalse(result.has_audio)
        self.assertEqual(info.audio_codec, "aac")

    def test_existing_destination_is_refused(self) -> None:
        destination = self.output / "c.mp4"
        normalize_clip(self.tools, self.video, destination, self._target())
        with self.assertRaises(NormalizationError):
            normalize_clip(self.tools, self.video, destination, self._target())

    def test_corrupt_source_fails_without_partial_output(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"not a video")
        destination = self.output / "broken_out.mp4"
        with self.assertRaises(NormalizationError):
            normalize_clip(self.tools, broken, destination, self._target())
        self.assertFalse(destination.exists())

    def test_source_integrity(self) -> None:
        digest = _sha256(self.video)
        normalize_clip(self.tools, self.video, self.output / "d.mp4", self._target())
        self.assertEqual(_sha256(self.video), digest)


if __name__ == "__main__":
    unittest.main()
