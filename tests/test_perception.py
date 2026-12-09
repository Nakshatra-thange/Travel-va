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


class SpeechActivityTests(unittest.TestCase):
    def run_windows(self, scores, settings=None):
        from perception.activity import SpeechActivity
        from perception.vad import Probability

        manager = SpeechActivity(settings) if settings else SpeechActivity()
        events = []
        for i, value in enumerate(scores):
            start = i * 512
            window = Probability(start, start + 512, value, value >= .5, 0,
                                 np.arange(start, start + 512).astype(np.int16))
            event = manager.observe(window)
            if event:
                events.append(event)
        return events, manager

    def test_short_noise_and_pause_inside_long_speech(self):
        self.assertEqual(self.run_windows([.8, .8, .1] * 4)[0], [])
        events, _ = self.run_windows([.05] * 10 + [.8] * 40 + [.1] * 4 + [.8] * 12 + [.1] * 10)
        self.assertEqual([e.kind for e in events if e.kind != "speech_activity"], ["speech_start", "speech_end"])
        start = events[0]
        self.assertEqual((start.sample, start.decision_sample, start.preroll_start), (5120, 6656, 1024))
        np.testing.assert_array_equal(start.preroll, np.arange(1024, 6656, dtype=np.int16))
        self.assertEqual(events[-1].decision_sample - events[-1].sample, 5120)

    def test_adjacent_segments_do_not_duplicate_preroll_and_reset_on_gap(self):
        from perception.activity import ActivitySettings
        from perception.vad import Probability

        events, manager = self.run_windows([.8] * 3 + [.1] * 2 + [.8] * 3,
                                          ActivitySettings(stop_windows=2))
        starts = [e for e in events if e.kind == "speech_start"]
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[1].preroll_start, starts[0].decision_sample)
        manager.observe(Probability(10000, 10512, .1, False, 0, np.zeros(512, np.int16)))
        self.assertFalse(manager.active)
        self.assertEqual(len(manager.history), 1)
