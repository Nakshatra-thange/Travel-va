import unittest
import wave
from pathlib import Path

import numpy as np

from transport.preprocessing import FRAME_SAMPLES, RNNOISE_PATH, RNNoise, RNNoiseLibrary, SignalLevels


def speech():
    with wave.open(str(Path(__file__).resolve().parents[1] / "evaluation/fixtures/clean.wav")) as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")


@unittest.skipUnless(RNNOISE_PATH.is_file(), "Optional native RNNoise library is not installed")
class RNNoiseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = RNNoiseLibrary()

    def stream(self):
        stream = RNNoise(self.library)
        self.addCleanup(stream.close)
        return stream

    def test_frame_contract_and_closed_state(self):
        stream = self.stream()
        for pcm in (np.zeros(479, np.int16), np.zeros((480, 2), np.int16), np.zeros(480, np.float32)):
            with self.subTest(shape=pcm.shape, dtype=pcm.dtype), self.assertRaises(ValueError):
                stream.process(pcm)
        stream.close()
        stream.close()
        with self.assertRaises(RuntimeError):
            stream.process(np.zeros(FRAME_SAMPLES, np.int16))

    def test_silence(self):
        stream = self.stream()
        silent = np.zeros(FRAME_SAMPLES, np.int16)
        for _ in range(10):
            np.testing.assert_array_equal(stream.process(silent), silent)

    def test_pcm_scale_and_saturation(self):
        stream = self.stream()
        native = stream.native
        stream.native = type("Identity", (), {
            "rnnoise_process_frame": staticmethod(lambda state, out, inp: None),
        })
        try:
            pcm = np.resize(np.array([-32768, -16384, 0, 1234, 32767], np.int16), FRAME_SAMPLES)
            np.testing.assert_array_equal(stream.process(pcm), pcm)

            def amplify(state, out, inp):
                for index in range(FRAME_SAMPLES):
                    out[index] = inp[index] * 2

            stream.native.rnnoise_process_frame = staticmethod(amplify)
            np.testing.assert_array_equal(stream.process(pcm), np.clip(pcm.astype(np.int32) * 2, -32768, 32767))
        finally:
            stream.native = native

    def test_clean_and_noisy_speech_with_independent_state(self):
        clean = speech()
        noise = np.random.default_rng(42).normal(0, 550, clean.size)
        noisy = np.clip(clean + noise, -32768, 32767).astype(np.int16)
        clean_stream, noisy_stream, duplicate = self.stream(), self.stream(), self.stream()
        outputs = []
        for offset in range(0, len(clean) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
            clean_chunk = clean[offset:offset + FRAME_SAMPLES]
            noisy_chunk = noisy[offset:offset + FRAME_SAMPLES]
            output = clean_stream.process(clean_chunk)
            self.assertEqual((output.shape, output.dtype), ((480,), np.dtype("int16")))
            np.testing.assert_array_equal(noisy_stream.process(noisy_chunk), duplicate.process(noisy_chunk))
            outputs.append(output)
        self.assertGreater(np.max(np.abs(np.concatenate(outputs).astype(np.int32))), 100)
        self.assertFalse(np.array_equal(outputs[-1], self.stream().process(clean_chunk)))


class SignalLevelTests(unittest.TestCase):
    def test_silence_and_quiet_signal(self):
        levels = SignalLevels(window_samples=4)
        self.assertIsNone(levels.add(np.zeros(2, np.int16)))
        self.assertTrue(levels.add(np.zeros(2, np.int16))["near_zero"])
        quiet = levels.add(np.full(4, 16, np.int16))
        self.assertTrue(quiet["near_zero"])
        self.assertAlmostEqual(quiet["rms"], 16 / 32768)
        self.assertEqual(quiet["clipped_percent"], 0)

    def test_peak_rms_and_clipping(self):
        levels = SignalLevels(window_samples=4)
        report = levels.add(np.array([-32768, 32767, 0, -16384], np.int16))
        self.assertEqual(report["peak"], 1.0)
        self.assertAlmostEqual(report["rms"], ((1 + (32767 / 32768)**2 + .25) / 4)**.5)
        self.assertEqual(report["clipped_percent"], 50)
        self.assertFalse(report["near_zero"])
