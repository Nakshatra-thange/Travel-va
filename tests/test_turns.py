import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from perception.asr import Transcript
from perception.turns import State, TurnManager, TurnSettings


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.committed = []
        self.interrupted = []
        self.book = TurnManager("room", TurnSettings(),
                                lambda name, **data: self.events.append((name, data)),
                                self.committed.append, self.interrupted.append)
        self.book.attach("mic")

    def frames(self, n, probability):
        for _ in range(n):
            start = self.book.sample
            self.book.observe("mic", SimpleNamespace(start_sample=start, end_sample=start + 512,
                                                     value=probability))

    def final(self, text, key, end=None):
        self.book.accept("mic", Transcript("final", text, end_sample=end or self.book.sample, event_id=key))

    def test_longer_buffer_accepts_late_final_without_delaying_a_timely_final(self):
        self.book.settings = TurnSettings("fixed", 600, timeout_ms=2400)
        self.frames(20, .95)
        end = self.book.sample
        self.book.accept("mic", Transcript("partial", "Find flights from"))
        self.frames(65, .01)
        self.assertEqual(self.committed, [])
        self.final("Find flights from Pune to Delhi tomorrow", "late", end=end)
        self.frames(20, .01)
        turn, = self.committed
        self.assertFalse(turn.used_partial)
        self.assertLess(turn.decision_sample - end, 2400*16)

        self.frames(20, .95)
        end = self.book.sample
        self.final("Show evening departures", "timely", end=end)
        self.frames(21, .01)
        self.assertEqual(len(self.committed), 2)
        self.assertEqual(self.committed[-1].decision_sample - end, 19*512)

    def test_stable_partial_emits_once_until_revision(self):
        self.frames(20, .95)
        self.book.accept("mic", Transcript("partial", "Find flights"))
        self.frames(6, .03)
        self.assertIsNone(self.book.take_stable_partial())
        self.frames(1, .03)
        self.assertEqual(self.book.take_stable_partial(), "Find flights")
        self.assertIsNone(self.book.take_stable_partial())
        self.book.accept("mic", Transcript("partial", "Find flights tomorrow"))
        self.frames(7, .03)
        self.assertEqual(self.book.take_stable_partial(), "Find flights tomorrow")

    def test_provider_final_does_not_commit_while_speaking(self):
        self.frames(20, .95)
        self.final("Book my flight", "a")
        self.assertEqual(self.book.state, State.USER_SPEAKING)
        self.assertEqual(self.committed, [])
        self.frames(15, .01)
        self.final("Book my flight", "a")
        self.final("Book my flight", "different-provider-id", end=self.book.end)
        self.frames(90, .01)
        self.assertEqual([turn.transcript for turn in self.committed], ["Book my flight"])
        self.assertEqual(self.committed[0].speech_start_sample, 0)

    def test_mid_sentence_pause_and_new_segment(self):
        self.frames(20, .99)
        self.final("Mujhe kal Pune se", "a")
        self.frames(20, .0)
        self.assertEqual(self.book.last_decision.reason, "unfinished_construction")
        self.frames(12, .95)
        self.frames(14, .01)
        self.assertEqual(self.committed, [])
        self.final("Delhi jaana hai", "b", end=self.book.end)
        self.assertEqual(self.committed[0].transcript, "Mujhe kal Pune se Delhi jaana hai")

    def test_partial_revisions_and_spoken_repair(self):
        self.frames(18, .9)
        self.book.accept("mic", Transcript("partial", "two people"))
        self.book.accept("mic", Transcript("partial", "two passengers"))
        self.frames(12, .0)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.book.last_decision.reason, "awaiting_provider_final")
        self.final("Two passengers, sorry, three passengers", "a", end=self.book.end)
        turn, = self.committed
        self.assertEqual([entry.raw for entry in turn.raw_history],
                         ["two people", "two passengers", "Two passengers, sorry, three passengers"])
        self.assertEqual([repair.marker for repair in turn.repairs], ["sorry"])
        self.assertFalse(turn.used_partial)

    def test_stale_track_cannot_commit_or_finish_new_generation(self):
        self.frames(20, .98)
        self.final("Hello there", "one")
        self.frames(14, .0)
        first, = self.committed
        self.book.attach("replacement")
        self.book.accept("mic", Transcript("final", "late result", end_sample=100_000))
        self.book.playback_finished(first.generation_id)
        self.assertFalse(self.book.start_playback(first.generation_id))
        self.assertEqual(self.book.state, State.LISTENING)
        self.assertIsNone(self.book.committed)
        self.book.detach("replacement")
        self.assertEqual(self.book.state, State.IDLE)

    def test_interruption_ignores_single_frame_and_preserves_onset(self):
        self.frames(18, .98)
        self.final("Book a flight", "a")
        self.frames(13, .0)
        turn, = self.committed
        self.assertTrue(self.book.start_playback(turn.generation_id))
        self.frames(1, .99)
        self.frames(1, .05)
        self.assertFalse(self.interrupted)
        onset = self.book.sample
        self.frames(5, .95)
        event, = self.interrupted
        self.assertEqual(event.speech_start_sample, onset)
        self.assertEqual(event.generation_id, turn.generation_id)
        self.book.playback_finished(turn.generation_id)
        self.assertEqual(self.book.state, State.USER_SPEAKING)
        self.assertFalse(self.book.start_playback(turn.generation_id))
        self.final("No, tomorrow morning", "b")
        self.frames(20, .01)
        self.assertEqual(len(self.committed), 2)
        self.assertEqual(self.committed[-1].speech_start_sample, onset)

    def test_timed_late_final_and_untimed_orphan_do_not_replace_next_turn(self):
        self.frames(20, .9)
        old_end = self.book.sample
        self.final("Book a flight", "a")
        self.frames(15, .0)
        self.frames(10, .95)
        self.final("Belated first segment", "late", end=old_end)
        self.book.accept("mic", Transcript("final", "Orphan final"))
        self.final("Actually tomorrow", "b")
        self.frames(15, .0)
        self.assertEqual([event.transcript for event in self.committed],
                         ["Book a flight", "Actually tomorrow"])

    def test_timeout_is_bounded_for_partial_and_missing_transcript(self):
        self.frames(12, .95)
        self.book.accept("mic", Transcript("partial", "I want to"))
        self.frames(60, .0)
        self.assertEqual(len(self.committed), 1)
        self.assertTrue(self.committed[0].used_partial)
        self.assertEqual(self.committed[0].reason, "transcript_timeout")
        self.frames(10, .95)
        self.frames(60, .0)
        self.assertEqual(self.book.state, State.LISTENING)
        self.assertEqual(self.book.last_decision.reason, "timeout_without_usable_transcript")

    def test_travel_final_grace_admits_late_final_and_remains_bounded(self):
        self.book.settings = TurnSettings("fixed", recover_transcript=True)
        self.frames(12, .95)
        end = self.book.sample
        self.book.accept("mic", Transcript("partial", "Find flights from"))
        self.frames(60, .0)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.book.last_decision.reason, "awaiting_final_grace")
        self.final("Find flights from Chennai to Delhi", "first", end)
        self.assertEqual(self.committed[0].transcript, "Find flights from Chennai to Delhi")
        self.assertFalse(self.committed[0].used_partial)
        self.assertEqual([event.raw for event in self.committed[0].raw_history],
                         ["Find flights from", "Find flights from Chennai to Delhi"])

        self.frames(12, .95)
        self.book.accept("mic", Transcript("partial", "Actually tomorrow", end_sample=self.book.sample))
        self.frames(68, .0)
        self.assertEqual(len(self.committed), 2)
        self.assertTrue(self.committed[1].used_partial)

    def test_travel_recovery_commits_once_without_usable_transcript(self):
        self.book.settings = TurnSettings("fixed", recover_transcript=True)
        self.frames(12, .95)
        end = self.book.sample
        self.frames(80, .0)
        turn, = self.committed
        self.assertEqual((turn.transcript, turn.reason), ("", "missing_transcript"))
        self.final("Find flights from Pune to Delhi tomorrow", "late", end)
        self.frames(60, .0)
        self.assertEqual(len(self.committed), 1)

    def test_truncated_route_final_waits_then_requests_repair(self):
        self.book.settings = TurnSettings("fixed", recover_transcript=True)
        self.frames(12, .95)
        self.final("Find flights from.", "truncated")
        self.frames(20, .0)
        self.assertEqual(self.book.last_decision.reason, "awaiting_complete_route")
        self.assertEqual(self.committed, [])
        self.frames(60, .0)
        self.assertEqual(self.committed[0].reason, "incomplete_transcript")

    def test_early_asr_event_stages_until_vad_and_other_room_isolated(self):
        other = TurnManager("other-room", TurnSettings(), lambda *args, **kwargs: None)
        other.attach("mic")
        self.final("Yes please", "a", end=2000)
        self.frames(5, .9)
        self.frames(15, .0)
        turn, = self.committed
        self.assertEqual((turn.transcript, other.state), ("Yes please", State.LISTENING))


class ModelRaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_acoustic_prediction_ignored_after_resumption_and_detach(self):
        import numpy as np

        from perception.smart_turn import SmartTurnGate

        model = SimpleNamespace(slots=asyncio.Semaphore(1), predict=Mock(return_value=.91))
        turns = []
        manager = TurnManager("room", TurnSettings("smart-turn"), Mock(), turns.append)
        manager.attach("mic")
        gate = SmartTurnGate("mic", manager, model, Mock())

        def emit(n, probability):
            for _ in range(n):
                window = SimpleNamespace(start_sample=manager.sample, end_sample=manager.sample + 512,
                                         value=probability, samples=np.zeros(512, dtype=np.int16))
                manager.observe("mic", window)
                gate.observe(window)

        emit(20, .99)
        manager.accept("mic", Transcript("final", "Book a train", end_sample=manager.end))
        emit(5, .01)
        old_anchor = gate.anchor
        emit(2, .99)
        await gate.task
        model.predict.assert_not_called()
        manager.set_prediction("mic", old_anchor, .99)
        self.assertIsNone(manager.prediction)
        manager.accept("mic", Transcript("final", "to Delhi", end_sample=manager.end, event_id="resumed"))
        emit(5, .01)
        await gate.task
        model.predict.assert_called_once()
        emit(8, .01)
        self.assertEqual(len(turns), 1)
        manager.detach("mic")
        self.assertFalse(manager.is_current(turns[0].generation_id))
        manager.set_prediction("mic", gate.anchor, .99)
        self.assertEqual(manager.state, State.IDLE)

    async def test_cancel_owns_only_the_matching_playback_generation(self):
        from transport.room import Session

        task = asyncio.create_task(asyncio.sleep(10))
        session = object.__new__(Session)
        session.response = (7, "mic")
        session.response_task = task
        session.response_source = Mock()
        self.assertFalse(session.cancel_response(6))
        self.assertTrue(session.cancel_response(7))
        self.assertFalse(session.cancel_response(7))
        session.response_source.clear_queue.assert_called_once_with()
        with self.assertRaises(asyncio.CancelledError):
            await task
