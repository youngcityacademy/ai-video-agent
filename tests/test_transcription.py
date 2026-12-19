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
    condition_audio,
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


class RecordingFakeModel:
    """FakeModel that records call kwargs and can fail only when VAD is on."""

    def __init__(self, segments=None, *, fail_when_vad: bool = False):
        self._inner = FakeModel(segments)
        self._fail_when_vad = fail_when_vad
        self.calls: list[dict] = []

    def transcribe(self, samples, **kwargs):
        self.calls.append(dict(kwargs))
        if self._fail_when_vad and kwargs.get("vad_filter"):
            raise RuntimeError("VAD exploded")
        return self._inner.transcribe(samples, **kwargs)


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


class ConditionAudioTests(unittest.TestCase):
    def test_quiet_audio_is_amplified(self) -> None:
        quiet = np.full(1000, 0.01, dtype=np.float32)
        conditioned, note = condition_audio(quiet)
        self.assertIn("amplified", note or "")
        self.assertGreater(
            float(np.abs(conditioned).max()), float(np.abs(quiet).max())
        )

    def test_normal_audio_is_unchanged(self) -> None:
        normal = np.linspace(-0.5, 0.5, 100).astype(np.float32)
        conditioned, note = condition_audio(normal)
        self.assertIsNone(note)
        np.testing.assert_array_equal(conditioned, normal)

    def test_gain_is_capped_and_output_clipped(self) -> None:
        tiny = np.full(100, 0.0001, dtype=np.float32)
        conditioned, note = condition_audio(tiny)
        self.assertIn("60.0x", note or "")
        self.assertLessEqual(float(np.abs(conditioned).max()), 1.0)

    def test_empty_audio_is_untouched(self) -> None:
        conditioned, note = condition_audio(np.array([], dtype=np.float32))
        self.assertEqual(conditioned.size, 0)
        self.assertIsNone(note)

    def test_clip_records_amplification_warning(self) -> None:
        with mock.patch.object(
            transcription_module, "extract_audio",
            return_value=np.full(16000, 0.01, dtype=np.float32),
        ), mock.patch.object(
            transcription_module, "first_audio_codec", return_value="aac"
        ):
            record = transcribe_clip(
                FakeModel(), self._tools_for_clip(), clip_id="c", clip_index=0,
                source_path=Path(__file__),
            )
        self.assertTrue(any("amplified" in warning for warning in record.warnings))

    @staticmethod
    def _tools_for_clip():
        try:
            return discover_ffmpeg()
        except FFmpegNotFoundError as exc:
            raise unittest.SkipTest(f"FFmpeg not available: {exc}") from None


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
        self.assertEqual(record.start_time, 0.5)
        self.assertLessEqual(record.end_time, record.duration)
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

    # ---- M5c: VAD and quality handling ----

    def test_vad_is_requested_by_default(self) -> None:
        model = RecordingFakeModel()
        record = transcribe_clip(
            model, self.tools, clip_id="c", clip_index=0, source_path=self.video
        )
        self.assertEqual(record.status, "success")
        self.assertTrue(model.calls[0]["vad_filter"])

    def test_vad_can_be_disabled(self) -> None:
        model = RecordingFakeModel()
        transcribe_clip(
            model, self.tools, clip_id="c", clip_index=0, source_path=self.video, vad=False
        )
        self.assertFalse(model.calls[0]["vad_filter"])

    def test_vad_failure_falls_back_and_is_recorded(self) -> None:
        model = RecordingFakeModel(fail_when_vad=True)
        record = transcribe_clip(
            model, self.tools, clip_id="c", clip_index=0, source_path=self.video, vad=True
        )
        self.assertEqual(record.status, "success")
        self.assertEqual(len(model.calls), 2)
        self.assertTrue(any("without VAD" in warning for warning in record.warnings))

    def test_vad_unavailable_disables_it_for_the_job(self) -> None:
        edl = self.root / "vad_edl.json"
        edl.write_text(
            json.dumps(
                {
                    "milestone": "M3",
                    "clips": [
                        {"clip_index": 0, "status": "success", "output_path": str(self.video)}
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(
            transcription_module, "vad_available", return_value=(False, "onnx missing")
        ):
            document = transcribe_plan(
                load_edl(edl), self.tools, RecordingFakeModel(), vad=True
            )
        self.assertFalse(document.engine["vad"]["enabled"])
        self.assertEqual(document.engine["vad"]["reason"], "onnx missing")

    def test_vad_available_on_this_machine(self) -> None:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            self.skipTest("faster-whisper is not installed in this environment")
        available, reason = transcription_module.vad_available()
        self.assertTrue(available, reason)

    def test_speech_regions_and_timestamps_are_preserved(self) -> None:
        segments = [
            SimpleNamespace(start=0.5, end=1.0, text=" first region", avg_logprob=-0.2, no_speech_prob=0.01),
            SimpleNamespace(start=2.0, end=2.5, text=" second region", avg_logprob=-0.2, no_speech_prob=0.01),
        ]
        record = transcribe_clip(
            FakeModel(segments), self.tools, clip_id="c", clip_index=0, source_path=self.video
        )
        self.assertEqual(
            [(segment.start, segment.end) for segment in record.segments],
            [(0.5, 1.0), (2.0, 2.5)],
        )

    def test_uncertain_segments_are_flagged_not_removed(self) -> None:
        segments = [
            SimpleNamespace(
                start=0.2, end=0.8, text=" applause", avg_logprob=-1.5,
                no_speech_prob=0.9, compression_ratio=3.1,
            )
        ]
        record = transcribe_clip(
            FakeModel(segments), self.tools, clip_id="c", clip_index=0, source_path=self.video
        )
        self.assertEqual(len(record.segments), 1)
        flags = set(record.segments[0].flags)
        self.assertTrue({"high_no_speech", "low_confidence", "high_compression"} <= flags)
        self.assertEqual(record.segments[0].no_speech_prob, 0.9)

    def test_repeated_text_is_flagged(self) -> None:
        segments = [
            SimpleNamespace(start=0.1, end=0.5, text=" Thank you.", avg_logprob=-0.5, no_speech_prob=0.1),
            SimpleNamespace(start=0.6, end=1.0, text=" Thank you.", avg_logprob=-0.5, no_speech_prob=0.1),
        ]
        record = transcribe_clip(
            FakeModel(segments), self.tools, clip_id="c", clip_index=0, source_path=self.video
        )
        self.assertEqual(len(record.segments), 2)
        self.assertIn("repeated_text", record.segments[1].flags)

    def test_invalid_timestamps_are_dropped_or_clamped(self) -> None:
        segments = [
            SimpleNamespace(start=3.0, end=1.0, text=" reversed", avg_logprob=-0.2, no_speech_prob=0.1),
            SimpleNamespace(start=-1.0, end=1.0, text=" negative", avg_logprob=-0.2, no_speech_prob=0.1),
        ]
        record = transcribe_clip(
            FakeModel(segments), self.tools, clip_id="c", clip_index=0, source_path=self.video
        )
        self.assertEqual(len(record.segments), 1)
        self.assertEqual((record.segments[0].start, record.segments[0].end), (0.0, 1.0))
        self.assertTrue(any("dropped" in warning for warning in record.warnings))

    def test_very_short_audio(self) -> None:
        with mock.patch.object(
            transcription_module, "extract_audio", return_value=np.zeros(1000, dtype=np.float32)
        ):
            record = transcribe_clip(
                FakeModel([SimpleNamespace(start=0.0, end=0.05, text=" hi", avg_logprob=-0.2, no_speech_prob=0.1)]),
                self.tools, clip_id="c", clip_index=0, source_path=self.video,
            )
        self.assertEqual(record.status, "success")
        self.assertAlmostEqual(record.duration or 0, 0.0625, places=2)

    def test_silence_only_audio_has_no_segments(self) -> None:
        # A VAD-aware fake: silence yields no segments when VAD is on.
        record = transcribe_clip(
            FakeModel(segments=[]), self.tools,
            clip_id="c", clip_index=0, source_path=self.video,
        )
        self.assertEqual(record.status, "skipped")
        self.assertIn("No speech", record.error)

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
