import unittest

import numpy as np

from evaluation.benchmark import fixtures
from perception.vad import MODEL, Vad, load_model
from transport.pipeline import PcmChunk
from transport.resampling import StreamingResampler


def pcm16k(source):
    converter = StreamingResampler()
    return np.concatenate((converter.process(source), converter.finish()))


@unittest.skipUnless(MODEL.is_file(), "Install the pinned Silero model with scripts/install-silero.sh")
class SileroTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = load_model()
        cls.data = fixtures()

    def scan(self, pcm, size):
        vad = Vad(self.model)
        scores = []
        for offset in range(0, len(pcm), size):
            scores.extend(vad.push(PcmChunk(pcm[offset:offset + size], 16000, offset, 7)))
        return scores, len(vad.pending)

    def test_silence_clean_and_noisy_speech(self):
        for name in ("silence", "clean", "stationary_10db", "nonstationary_5db"):
            with self.subTest(name=name):
                scores, tail = self.scan(pcm16k(self.data[name]), 300)
                self.assertEqual(len(scores) * 512 + tail, 64000)
                self.assertTrue(all(0 <= item.value <= 1 for item in scores))
                self.assertEqual(any(item.speech for item in scores), name != "silence")

    def test_variable_chunks_state_isolation_and_reset(self):
        pcm = pcm16k(self.data["clean"])
        a, _ = self.scan(pcm, 512)
        b, _ = self.scan(pcm, 301)
        np.testing.assert_array_equal([p.value for p in a], [p.value for p in b])
        vad, other = Vad(self.model), Vad(self.model)
        vad.push(PcmChunk(pcm[:4096], 16000, 0, 7))
        self.assertEqual(other.push(PcmChunk(pcm[:512], 16000, 0, 7))[0].value, a[0].value)
        reset = vad.push(PcmChunk(pcm[:512], 16000, 9000, 7))[0]
        self.assertEqual((reset.start_sample, reset.value), (9000, a[0].value))
