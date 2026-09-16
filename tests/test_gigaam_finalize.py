"""Regression test for flushing an unfinished GigaAM utterance."""

import unittest

import numpy as np

from recognition.gigaam_engine import GigaAMRecognizer
from utils.config import RecognitionConfig


class _FakeModel:
    def transcribe(self, path):
        return "Финальная фраза"


class TestGigaAMFinalize(unittest.TestCase):
    def test_finalize_stream_flushes_pending_speech(self):
        recognizer = GigaAMRecognizer(RecognitionConfig())
        recognizer._is_loaded = True
        recognizer._model = _FakeModel()

        silence = np.zeros(512, dtype=np.int16).tobytes()
        speech = np.full(int(0.4 * 16000), 2000, dtype=np.int16).tobytes()
        list(recognizer.recognize_stream(silence))
        list(recognizer.recognize_stream(speech))

        results = list(recognizer.finalize_stream())

        self.assertEqual([result.text for result in results], ["Финальная фраза"])
        self.assertFalse(recognizer._has_speech)

    def test_quiet_part_inside_utterance_does_not_flush_early(self):
        recognizer = GigaAMRecognizer(RecognitionConfig(vad_threshold=600))
        recognizer._is_loaded = True
        recognizer._model = _FakeModel()

        silence = np.zeros(512, dtype=np.int16).tobytes()
        loud = np.full(512, 1000, dtype=np.int16).tobytes()
        quiet_speech = np.full(512, 360, dtype=np.int16).tobytes()

        # Сначала калибруем фон, затем начинаем громкой речью и продолжаем
        # более тихо. Тихая часть не должна завершить ту же фразу.
        list(recognizer.recognize_stream(silence))
        list(recognizer.recognize_stream(loud))
        results = []
        for _ in range(8):
            results.extend(recognizer.recognize_stream(quiet_speech))

        self.assertEqual(results, [])
        self.assertTrue(recognizer._has_speech)


if __name__ == "__main__":
    unittest.main()
