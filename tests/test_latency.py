import asyncio
from types import SimpleNamespace
import unittest

from evaluation.latency_benchmark import CASES, FLIGHT, paired_case
from evaluation.voice_benchmark import NOW
from perception.sarvam import SarvamProvider
from travel_intelligence.dialogue import LiveTravel, TravelDialogue
from travel_intelligence.registry import Registry


class SettingsTests(unittest.TestCase):
    def test_provider_experiment_defaults_to_implicit_vad(self):
        self.assertNotIn("silence_duration_ms", SarvamProvider("test").query)
        self.assertEqual(SarvamProvider("test", silence_duration_ms=800).query["silence_duration_ms"], 800)
        with self.assertRaises(ValueError):
            SarvamProvider("test", silence_duration_ms=200)


class SpeculationTests(unittest.IsolatedAsyncioTestCase):
    async def test_matching_draft_only_and_fingerprint_changes(self):
        registry = Registry()
        original, changed, pnr = await asyncio.gather(
            paired_case(0, CASES[0], 1, registry, True),
            paired_case(9, CASES[9], 1, registry, True),
            paired_case(16, CASES[16], 1, registry, True),
        )
        self.assertEqual(original["calls"], ["search_flights"])
        self.assertEqual(original["events"][-1]["outcome"], "hit")
        self.assertEqual(changed["events"][-1]["outcome"], "fingerprint_mismatch")
        self.assertEqual(changed["arguments"]["passengers"], 3)
        self.assertEqual(changed["calls"], ["search_flights", "search_flights"])
        self.assertEqual(pnr["calls"], ["get_pnr_status"])
        self.assertFalse(any(event["event"] == "travel_speculation_issued" for event in pnr["events"]))

    async def test_old_interrupt_cannot_cancel_new_draft_or_publish(self):
        delivery = []
        travel = LiveTravel(speculate=True)
        travel.open("room", delivery.append)
        travel.stage("room", 7, FLIGHT, lambda: True, NOW)
        draft = travel.drafts["room"]
        travel.interrupt(SimpleNamespace(session_id="room", generation_id=6))
        self.assertIs(travel.drafts["room"], draft)
        await draft.task
        self.assertEqual(delivery, [])
        travel.interrupt(SimpleNamespace(session_id="room", generation_id=7))
        self.assertNotIn("room", travel.drafts)
        self.assertEqual(draft.outcome, "interrupted")
        travel.close("room")

    async def test_constraint_revision_and_close_retire_old_drafts(self):
        travel = LiveTravel(speculate=True)
        travel.open("room")
        travel.stage("room", 1, FLIGHT, lambda: True, NOW)
        first = travel.drafts["room"]
        travel.invalidate_draft("room", 1, FLIGHT + " for three passengers")
        travel.stage("room", 1, FLIGHT + " for three passengers", lambda: True, NOW)
        second = travel.drafts["room"]
        travel.close("room")
        await asyncio.gather(first.task, second.task, return_exceptions=True)
        self.assertTrue(first.task.cancelled())
        self.assertTrue(second.task.cancelled())
        self.assertEqual(first.outcome, "revised_partial")
        self.assertEqual(second.outcome, "room_closed")


class MissingTranscriptTests(unittest.IsolatedAsyncioTestCase):
    async def test_repair_only_preserves_previous_route_without_dispatch(self):
        dialogue = TravelDialogue("room")
        first = SimpleNamespace(session_id="room", generation_id=1, turn_id=1, transcript=FLIGHT, repairs=())
        accepted = await dialogue.consume(first, lambda: True, NOW)
        for generation, reason, raw in ((2, "missing_transcript", ""), (3, "incomplete_transcript", "Find flights from.")):
            turn = SimpleNamespace(session_id="room", generation_id=generation, turn_id=generation,
                                   transcript=raw, repairs=(), reason=reason)
            clarification = await dialogue.consume(turn, lambda: True, NOW)
            self.assertEqual(clarification.clarification.slot, "transcript")
            self.assertIsNone(clarification.tool_arguments)
            self.assertEqual(clarification.validated_slots.origin, accepted.validated_slots.origin)
