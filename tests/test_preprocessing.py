import unittest
import wave
from pathlib import Path

import numpy as np

from transport.pipeline import AudioPipeline, AudioSettings
from transport.preprocessing import FRAME_SAMPLES, RNNOISE_PATH, RNNoise, RNNoiseLibrary, SignalLevels
from transport.resampling import StreamingResampler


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


class ResamplingTests(unittest.TestCase):
    def test_silence_sample_count_and_finish(self):
        resampler = StreamingResampler()
        first = resampler.process(np.zeros(480, np.int16))
        self.assertLess(first.size, 160)
        self.assertGreater(resampler.pending_samples, 0)
        tail = resampler.finish()
        self.assertEqual((first.size + tail.size, resampler.input_samples, resampler.output_samples),
                         (160, 480, 160))
        self.assertLessEqual(np.max(np.abs(tail)), 1)
        self.assertEqual(resampler.pending_samples, 0)
        self.assertEqual(resampler.finish().size, 0)
        with self.assertRaises(RuntimeError):
            resampler.process(np.zeros(1, np.int16))

    def test_passband_and_alias_rejection(self):
        t = np.arange(48000) / 48000
        for frequency in (440, 3000, 10000):
            with self.subTest(frequency=frequency):
                x = np.rint(12000 * np.sin(2 * np.pi * frequency * t)).astype(np.int16)
                resampler = StreamingResampler()
                y = np.concatenate((resampler.process(x), resampler.finish()))[200:-200]
                rms = np.sqrt(np.mean(y.astype(np.float64)**2))
                if frequency < 8000:
                    self.assertAlmostEqual(rms / (12000 / np.sqrt(2)), 1, delta=.02)
                else:
                    self.assertLess(rms / (12000 / np.sqrt(2)), .003)

    def test_chunk_boundaries_match_continuous_conversion(self):
        x = speech()
        full, chunks = StreamingResampler(), StreamingResampler()
        expected = np.concatenate((full.process(x), full.finish()))
        actual = np.concatenate([chunks.process(x[i:i+137]) for i in range(0, len(x), 137)]
                                + [chunks.finish()])
        self.assertEqual(len(actual), (len(x) + 1) // 3)
        self.assertLessEqual(np.max(np.abs(actual.astype(np.int32) - expected)), 2)

    def test_long_stream_sample_accounting_and_reset(self):
        resampler = StreamingResampler()
        x = np.zeros(480, np.int16)
        for _ in range(12_000):
            resampler.process(x)
        resampler.finish()
        self.assertEqual(resampler.output_samples, 1_920_000)
        resampler.reset()
        self.assertEqual((resampler.input_samples, resampler.output_samples), (0, 0))
        resampler.process(x)
        self.assertEqual(resampler.finish().size, 160)

    def test_invalid_format(self):
        resampler = StreamingResampler()
        for pcm in (np.zeros(480, np.float32), np.zeros((480, 2), np.int16)):
            with self.subTest(shape=pcm.shape, dtype=pcm.dtype), self.assertRaises(ValueError):
                resampler.process(pcm)
        self.assertEqual(resampler.finish().size, 0)


class AudioPipelineTests(unittest.TestCase):
    def test_typed_settings_defaults_and_validation(self):
        self.assertEqual(AudioSettings.from_query({}), AudioSettings())
        settings = AudioSettings.from_query({"noise_mode": "off", "echo_cancellation": "false",
                                             "auto_gain_control": "false", "resample": "false"})
        self.assertEqual(settings.as_dict(), dict(noise_mode="off", echo_cancellation=False,
                                                 auto_gain_control=False, resample=False))
        for key, value in (("noise_mode", "invalid"), ("echo_cancellation", "1"), ("resample", "")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                AudioSettings.from_query({key: value})

    def test_output_samples_remain_contiguous_across_flush(self):
        stream = AudioPipeline(AudioSettings())
        chunks = []
        for frame in range(123):
            result, _, _ = stream.process(np.zeros(480, np.int16), 1_000_000 + frame * 10_000_000)
            if result is not None:
                chunks.append(result)
        tail, latency = stream.finish()
        self.assertEqual(latency["frames"], 23)
        chunks.append(tail)
        cursor = 0
        for chunk in chunks:
            self.assertEqual((chunk.sample_rate, chunk.start_sample, chunk.origin_arrival_ns),
                             (16000, cursor, 1_000_000))
            self.assertEqual(chunk.samples.dtype, np.int16)
            self.assertFalse(chunk.samples.flags.writeable)
            cursor += chunk.samples.size
        self.assertEqual(cursor, 123 * 160)
        self.assertEqual(stream.finish(), (None, None))

    def test_bypass_preserves_original_pcm(self):
        stream = AudioPipeline(AudioSettings(resample=False))
        pcm = np.arange(480, dtype=np.int16)
        chunk, levels, latency = stream.process(pcm, 123)
        self.assertTrue(np.shares_memory(chunk.samples, pcm))
        self.assertEqual((chunk.sample_rate, chunk.start_sample, chunk.origin_arrival_ns), (48000, 0, 123))
        self.assertIsNone(levels)
        self.assertIsNone(latency)
        self.assertIsNone(stream.finish()[0])


class EvaluationFixtureTests(unittest.TestCase):
    def test_deterministic_fixture_contract_and_snr(self):
        from evaluation.benchmark import fixtures

        first, second = fixtures(), fixtures()
        clean = first["clean"].astype(np.float64)
        self.assertEqual(len(first), 9)
        for name, clip in first.items():
            with self.subTest(fixture=name):
                self.assertEqual((clip.size, clip.dtype), (clean.size, np.dtype("int16")))
                np.testing.assert_array_equal(clip, second[name])
        for name, target in (("stationary_10db", 10), ("nonstationary_5db", 5)):
            residual = first[name] - clean
            snr = 20 * np.log10(np.linalg.norm(clean) / np.linalg.norm(residual))
            self.assertAlmostEqual(snr, target, delta=.1)
        self.assertFalse(first["silence"].any())
        self.assertFalse(first["echo_only"][:2880].any())
