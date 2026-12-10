from dataclasses import replace
from datetime import datetime
import unittest
from unittest.mock import AsyncMock

from perception.turns import TurnManager, TurnSettings
from travel_intelligence.dialogue import Clarification, TravelDialogue

REFERENCE = datetime.fromisoformat("2026-12-10T12:00:00+05:30")
FLIGHT = "I would like to book a flight from Pune to Bhopal."


class PendingAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, room, manager, text, **flags):
        turn = replace(manager.submit_text(text), **flags)
        return await room.consume(turn, lambda: True, REFERENCE)

    def dialogue(self):
        interpreter = AsyncMock()
        return (TravelDialogue("test", interpreter=interpreter),
                TurnManager("test", TurnSettings("fixed"), lambda *_args, **_kwargs: None),
                interpreter)

    async def test_exact_mock_conversation_and_complete_sentence(self):
        for flags in ({}, {"used_partial": True, "reason": "transcript_timeout"},
                      {"reason": "timeout_without_resumed_segment"}):
            with self.subTest(flags=flags):
                room, manager, interpreter = self.dialogue()
                first = await self.ask(room, manager, FLIGHT)
                self.assertEqual(first.clarification.slot, "travel_date")
                self.assertIsNone(first.tool_arguments)
                second = await self.ask(room, manager, "On 15th of December.", **flags)
                self.assertIsNone(second.clarification)
                self.assertTrue(second.tool_result.simulated)
                self.assertTrue(second.tool_result.offers)
                self.assertEqual(second.tool_arguments.travel_date.isoformat(), "2026-12-15")
                self.assertEqual(second.canonical_entities, first.canonical_entities)
                interpreter.interpret.assert_not_awaited()
        room, manager, _ = self.dialogue()
        full = await self.ask(room, manager, FLIGHT.rstrip(".") + " on 15th of December.")
        self.assertEqual(full.tool_arguments.travel_date.isoformat(), "2026-12-15")

    async def test_standalone_answers_with_and_without_partial_flag(self):
        cases = (
            (FLIGHT, "travel_date", "15th of December.", "travel_date", "2026-12-15", ()),
            (FLIGHT, "travel_date", "Tomorrow.", "travel_date", "2026-12-11", ()),
            ("Find flights from Pune tomorrow.", "destination", "Bhopal.", "destination", "iata:BHO", ()),
            ("Find trains to Bhopal Junction tomorrow.", "origin", "Pune Junction.", "origin", "rail:PA", ()),
            ("Find flights from Pune to Bhopal tomorrow.", "passengers", "Three passengers.", "passengers", 3, ()),
            ("Find trains from Pune Junction to Bhopal Junction tomorrow.", "travel_class", "3 AC.", "travel_class", "3ac", ()),
            ("Find trains from Delhi to Bhopal Junction tomorrow.", "origin", "Yes.", "origin", "rail:DLI", ("rail:DLI",)),
            ("Find flights from Pune to Bhopal on December 15.", "travel_date", "The same date.", "travel_date", "2026-12-15", ()),
        )
        for first, pending, text, slot, value, options in cases:
            for flagged in (False, True):
                with self.subTest(answer=text, flagged=flagged):
                    room, manager, interpreter = self.dialogue()
                    await self.ask(room, manager, first)
                    if (not room.state.pending_clarification or options):
                        room.state.pending_clarification = Clarification(slot=pending, question=f"Confirm {pending}?",
                                                                          options=list(options))
                        room.state.pending_issues[pending] = f"Confirm {pending}?"
                    self.assertEqual(room.state.pending_clarification.slot, pending)
                    before = room.state.confirmed.model_dump(mode="json", exclude_none=True)
                    result = await self.ask(room, manager, text, used_partial=flagged)
                    self.assertIsNone(result.clarification)
                    self.assertEqual(result.validated_slots.model_dump(mode="json")[slot], value)
                    for key, old in before.items():
                        if key != slot:
                            self.assertEqual(result.validated_slots.model_dump(mode="json")[key], old)
                    interpreter.interpret.assert_not_awaited()

    async def test_truncation_invalid_date_and_extra_words_still_block_dispatch(self):
        for text, flags in (
            ("On 15th of December.", {"history_truncated": True}),
            ("On 31st of February.", {"used_partial": True}),
            ("Tomorrow, but the destination is", {"used_partial": True}),
            ("", {"reason": "missing_transcript"}),
        ):
            with self.subTest(text=text, flags=flags):
                room, manager, _ = self.dialogue()
                first = await self.ask(room, manager, FLIGHT)
                turn = manager.submit_text(text or "placeholder")
                rejected = await room.consume(replace(turn, transcript=text, **flags), lambda: True, REFERENCE)
                self.assertEqual(rejected.clarification.slot, "transcript")
                self.assertIsNone(rejected.tool_arguments)
                self.assertEqual(rejected.canonical_entities, first.canonical_entities)
