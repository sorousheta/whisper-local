"""Reproducible tests without network access or model weights."""

import io
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from app import engine

RATE = engine.RATE
LOOP = "این که " * 48


def reply(*texts):
    parts = [SimpleNamespace(text=t, start=i, end=i + 1.0) for i, t in enumerate(texts)]
    return iter(parts), SimpleNamespace(language="fa")


class RecognitionTests(unittest.TestCase):
    def test_six_second_audio_decodes_once(self):
        samples = np.zeros(6 * RATE, dtype="<i2")
        samples[::RATE] = np.arange(1, 7) * 1000
        data = io.BytesIO()
        with wave.open(data, "wb") as w:
            w.setparams((1, 2, RATE, 0, "NONE", "none"))
            w.writeframes(samples.tobytes())
        data.seek(0)
        np.testing.assert_array_equal(engine.decode(data), samples / 32768.0)

    def test_phrase_detection(self):
        for text in [LOOP, "این‌که، " * 12, "خوب " * 15, "من اینجا هستم. " * 8,
                     "این که، اين كه، " * 8, "one two three four " * 5]:
            self.assertTrue(engine.looks_repetitive(text), text)
        for text in ["سلام، سلام!", "نه نه نه، صبر کن.", "یک دو سه، یک دو سه",
                     "این که خوبه، این که خوبه", "yes yes", ""]:
            self.assertFalse(engine.looks_repetitive(text), text)

    @patch("app.engine.speech_windows", return_value=[(0, 6 * RATE)])
    def test_retry_uses_the_same_audio_and_never_streams_the_loop(self, _):
        model = Mock()
        model.transcribe.side_effect = [reply(LOOP), reply("سلام سلام", "صبح به خیر")]
        events = list(engine.events(model, np.zeros(6 * RATE), "fa"))
        self.assertEqual([x["type"] for x in events], ["progress", "result"])
        self.assertNotIn("این که", str(events))
        final = events[-1]["data"]
        self.assertEqual(events[0]["text"], final["text"])
        self.assertEqual(final["text"], "سلام سلام صبح به خیر")
        self.assertEqual(final["retries"], 1)
        self.assertEqual(final["uncertain"], [])
        first, retry = model.transcribe.call_args_list
        self.assertIs(first.args[0], retry.args[0])
        self.assertFalse(first.kwargs["condition_on_previous_text"])
        self.assertGreater(len(first.kwargs["temperature"]), 1)
        self.assertGreater(retry.kwargs["no_repeat_ngram_size"], 0)

    @patch("app.engine.speech_windows", return_value=[(0, 6 * RATE), (8 * RATE, 10 * RATE)])
    def test_failed_retry_flagged_without_dropping_the_next_window(self, _):
        model = Mock()
        model.transcribe.side_effect = [
            reply(*(["این که این که"] * 4)), reply(LOOP), reply("ادامهٔ صحبت")
        ]
        data = engine.recognize(model, np.zeros(10 * RATE), "fa")
        self.assertEqual(model.transcribe.call_count, 3)
        self.assertEqual(data["uncertain"], [{"start": 0.0, "end": 6.0}])
        self.assertEqual(data["text"], "ادامهٔ صحبت")
        self.assertEqual(data["segments"][0]["start"], 8.0)
        self.assertEqual(data["segments"][0]["end"], 9.0)

    @patch("app.engine.speech_windows", return_value=[(0, RATE), (3 * RATE, 4 * RATE)])
    def test_valid_repeated_speech_and_auto_language(self, _):
        model = Mock()
        model.transcribe.side_effect = [reply("سلام"), reply("سلام")]
        data = engine.recognize(model, np.zeros(4 * RATE), "auto")
        self.assertEqual(data["text"], "سلام سلام")
        self.assertEqual(data["language"], "fa")
        first, second = model.transcribe.call_args_list
        self.assertIsNone(first.kwargs["language"])
        self.assertEqual(second.kwargs["language"], "fa")
        self.assertEqual(data["retries"], 0)

    @patch("app.engine.speech_windows", return_value=[])
    def test_silence_never_calls_whisper(self, _):
        model = Mock()
        data = engine.recognize(model, np.zeros(RATE), "auto")
        model.transcribe.assert_not_called()
        self.assertEqual(data["segments"], [])
        self.assertEqual(data["text"], "")


if __name__ == "__main__":
    unittest.main()
