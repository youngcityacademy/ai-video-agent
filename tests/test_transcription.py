"""Tests for local transcription (engine mocked; FFmpeg used for real audio)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import video_agent.transcription as transcription_module  # noqa: E402
from video_agent.assembly import load_edl  # noqa: E402
from video_agent.ffmpeg_manager import FFmpegNotFoundError, discover_ffmpeg  # noqa: E402
from video_agent.transcription import (  # noqa: E402
    SAMPLE_RATE,
    TranscriptionError,
    create_model,
    default_model_dir,
    extract_audio,
    transcribe_clip,
    transcribe_plan,
)


def _tools():
    try:
        return discover_ffmpeg()
    except FFmpegNotFoundError as exc:
        raise unittest.SkipTest(f"FFmpeg not available on this machine: {exc}") from None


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
    subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)


class FakeModel:
    """Stands in for faster-whisper's WhisperModel."""

    def __init__(self, segments=None, error: Exception | None = None):
        self._segments = segments if segments is not None else [
            SimpleNamespace(start=0.5, end=1.75, text=" Hello there", avg_logprob=-0.2, no_speech_prob=0.01),
            SimpleNamespace(start=2.0, end=3.25, text=" from the test", avg_logprob=-0.1, no_speech_prob=0.02),
        ]
        self._error = error

    def transcribe(self, samples, **kwargs):
        if self._error:
            raise self._error
        return iter(self._segments), SimpleNamespace(language="en")


class TranscriptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = _tools()
        cls._temporary = tempfile.TemporaryDirectory(prefix="video_agent_test_")
        cls.root = Path(cls._temporary.name)
        cls.video = cls.root / "speech.mp4"
        cls.silent = cls.root / "silent.mp4"
        _make_video(cls.tools.ffmpeg, cls.video)
        _make_video(cls.tools.ffmpeg, cls.silent, audio=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temporary.cleanup()

    def test_extract_audio_converts_to_16k_float32(self) -> None:
        samples = extract_audio(self.tools.ffmpeg, self.video)
        self.assertEqual(samples.dtype, np.float32)
        self.assertAlmostEqual(samples.size / SAMPLE_RATE, 3.0, delta=0.3)
        self.assertLessEqual(float(np.abs(samples).max()), 1.0)

    def test_extract_audio_without_stream_raises(self) -> None:
        with self.assertRaises(TranscriptionError):
            extract_audio(self.tools.ffmpeg, self.silent)

    def test_successful_transcription_with_fake_model(self) -> None:
        record = transcribe_clip(
            FakeModel(), self.tools, clip_id="clip_000", clip_index=0, source_path=self.video
        )
        self.assertEqual(record.status, "success")
        self.assertEqual(record.language, "en")
        self.assertEqual(len(record.segments), 2)
        self.assertEqual(record.text, "Hello there from the test")
        self.assertEqual((record.start_time, record.end_time), (0.5, 3.25))
        self.assertAlmostEqual(record.duration or 0, 3.0, delta=0.3)

    def test_empty_audio_is_skipped(self) -> None:
        with mock.patch.object(
            transcription_module, "extract_audio", return_value=np.array([], dtype=np.float32)
        ):
            record = transcribe_clip(
                FakeModel(), self.tools, clip_id="clip_000", clip_index=0, source_path=self.video
            )
        self.assertEqual(record.status, "skipped")
        self.assertIn("No audio samples", record.error)

    def test_missing_audio_is_skipped(self) -> None:
        record = transcribe_clip(
            FakeModel(), self.tools, clip_id="clip_000", clip_index=0, source_path=self.silent
        )
        self.assertEqual(record.status, "skipped")
        self.assertIn("no audio", record.error.lower())

    def test_invalid_audio_is_failed(self) -> None:
        corrupt = self.root / "corrupt.mp4"
        corrupt.write_bytes(b"not a video")
        record = transcribe_clip(
            FakeModel(), self.tools, clip_id="clip_000", clip_index=0, source_path=corrupt
        )
        self.assertEqual(record.status, "failed")
        self.assertTrue(record.error)

    def test_missing_file_is_failed(self) -> None:
        record = transcribe_clip(
            FakeModel(), self.tools, clip_id="clip_000", clip_index=0,
            source_path=self.root / "gone.mp4",
        )
        self.assertEqual(record.status, "failed")
        self.assertIn("not found", record.error.lower())

    def test_transcription_failure_is_recorded(self) -> None:
        record = transcribe_clip(
            FakeModel(error=RuntimeError("boom")), self.tools,
            clip_id="clip_000", clip_index=0, source_path=self.video,
        )
        self.assertEqual(record.status, "failed")
        self.assertIn("boom", record.error)

    def test_no_speech_is_skipped(self) -> None:
        record = transcribe_clip(
            FakeModel(segments=[]), self.tools,
            clip_id="clip_000", clip_index=0, source_path=self.video,
        )
        self.assertEqual(record.status, "skipped")
        self.assertIn("No speech", record.error)

    def test_model_loading_failure(self) -> None:
        with mock.patch.object(
            transcription_module, "_whisper_model_class", side_effect=ImportError("missing")
        ):
            with self.assertRaises(TranscriptionError):
                create_model()

        def broken(*args, **kwargs):
            raise RuntimeError("cannot load")

        with mock.patch.object(transcription_module, "_whisper_model_class", return_value=broken):
            with self.assertRaises(TranscriptionError):
                create_model()

    def test_multiple_clips_document_keeps_order_and_failures(self) -> None:
        edl = self.root / "edl.json"
        edl.write_text(
            json.dumps(
                {
                    "job_id": "m3-job",
                    "milestone": "M3",
                    "clips": [
                        {"clip_index": 0, "status": "success", "output_path": str(self.video)},
                        {"clip_index": 1, "status": "failed", "error": "corrupt source"},
                        {"clip_index": 2, "status": "success", "output_path": str(self.silent)},
                    ],
                }
            ),
            encoding="utf-8",
        )
        document = transcribe_plan(load_edl(edl), self.tools, FakeModel(), model_name="tiny.en")
        self.assertEqual([clip.clip_index for clip in document.clips], [0, 1, 2])
        self.assertEqual(
            document.summary(), {"requested": 3, "succeeded": 1, "skipped": 2, "failed": 0}
        )
        self.assertIn("M3 clip failed", document.clips[1].error)
        payload = document.to_dict()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["clips"][0]["segments"][0]["text"], "Hello there")
        self.assertEqual(default_model_dir().name, "faster-whisper")


@unittest.skipUnless(
    os.environ.get("VIDEO_AGENT_REAL_MODEL_TEST") == "1",
    "opt-in: set VIDEO_AGENT_REAL_MODEL_TEST=1 to run the real tiny.en test",
)
class RealModelTests(unittest.TestCase):
    def test_transcribes_sapi_speech(self) -> None:
        tools = _tools()
        model_dir = default_model_dir()
        if not any(model_dir.rglob("model.bin")):
            self.skipTest(f"tiny.en model not present in {model_dir}")
        with tempfile.TemporaryDirectory(prefix="video_agent_test_") as temporary:
            wav = Path(temporary) / "speech.wav"
            sentence = (
                "Hello. This is a test of the video agent transcription. "
                "The kitchen organizer is made of silicone."
            )
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.SetOutputToWaveFile('{wav}'); "
                f"$s.Speak('{sentence}'); $s.Dispose()"
            )
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", script],
                    capture_output=True, timeout=120, check=True,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                self.skipTest(f"Windows SAPI is not usable here: {exc}")
            samples = extract_audio(tools.ffmpeg, wav)
            model = create_model(model_dir=model_dir)
            record = transcribe_clip(
                model, tools, clip_id="clip_000", clip_index=0, source_path=wav
            )
        self.assertEqual(record.status, "success", record.error)
        expected = {"hello", "test", "video", "agent", "transcription", "kitchen", "silicone"}
        heard = set(record.text.lower().replace(".", "").split())
        self.assertGreaterEqual(len(expected & heard), 4, record.text)


if __name__ == "__main__":
    unittest.main()
