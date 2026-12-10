import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from travel_intelligence.context import EvidenceEdit, InterpretedUpdate
from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.parsing import IST
from travel_intelligence.registry import Registry
from travel_intelligence.tools import Dispatcher, ToolResult, TravelCard, TravelSource
from voice_agent.orchestrator import VoiceAgent
from voice_agent.render import GroundedRenderer


REFERENCE = datetime(2026, 12, 10, 12, tzinfo=IST)


def proposal(slot="origin", evidence="Mumbai"):
    return InterpretedUpdate(action="SET", intent="modify_preferences",
                             updates=[EvidenceEdit(slot=slot, evidence=evidence)], preserve=[],
                             clear=[], references=[], ambiguities=[], clarification_needed=False)


async def consume(room, n, text, current=lambda: True):
    turn = SimpleNamespace(session_id=room.state.session_id, turn_id=n, generation_id=n,
                           transcript=text, repairs=())
    return await room.consume(turn, current, REFERENCE)


class ContextualIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_contextual_model_applies_exact_evidence_and_skips_acknowledgements(self):
        interpreter = SimpleNamespace(interpret=AsyncMock(return_value=proposal()))
        room = TravelDialogue("room", interpreter=interpreter)
        await consume(room, 1, "Find flights from Pune to Bhopal on December 15.")
        changed = await consume(room, 2, "Let's leave out of Mumbai.")
        self.assertEqual(changed.tool_arguments.origin, "iata:BOM")
        self.assertEqual(changed.tool_arguments.destination, "iata:BHO")
        self.assertEqual(changed.validated_slots.travel_date.isoformat(), "2026-12-15")
        self.assertIn("context_interpreter", changed.latency_ms)
        self.assertEqual(interpreter.interpret.call_args.args[0]["timezone"], "Asia/Kolkata")
        result = await consume(room, 3, "Okay, thank you.")
        self.assertEqual(GroundedRenderer(room.registry).render(result, "en").speech, ("You're welcome!",))
        self.assertIsNone(result.tool_arguments)
        interpreter.interpret.assert_awaited_once()

    async def test_contextual_model_cannot_invent_or_move_evidence_to_another_role(self):
        for edit in (proposal("origin", "Delhi"), proposal("destination", "Mumbai"),
                     proposal("travel_date", "Mumbai"), proposal("origin", "iata:BOM")):
            with self.subTest(edit=edit):
                interpreter = SimpleNamespace(interpret=AsyncMock(return_value=edit))
                room = TravelDialogue("room", interpreter=interpreter)
                await consume(room, 1, "Find flights from Pune to Bhopal on December 15.")
                result = await consume(room, 2, "Let's leave out of Mumbai.")
                self.assertIsNone(result.tool_arguments)
                self.assertEqual(result.validated_slots.origin, "iata:PNQ")
                self.assertEqual(result.validated_slots.destination, "iata:BHO")

    async def test_stale_hosted_result_cannot_overwrite_newer_confirmed_state(self):
        started, resume = asyncio.Event(), asyncio.Event()

        async def interpret(_):
            started.set()
            await resume.wait()
            return proposal()

        room = TravelDialogue("room", interpreter=SimpleNamespace(interpret=interpret))
        await consume(room, 1, "Find flights from Pune to Bhopal on December 15.")
        old = asyncio.create_task(consume(room, 2, "Let's leave out of Mumbai."))
        try:
            await asyncio.wait_for(started.wait(), 1)
            current = await consume(room, 3, "Actually three passengers.")
            self.assertEqual(current.validated_slots.passengers, 3)
        finally:
            resume.set()
            self.assertIsNone(await old)
        self.assertEqual(room.state.confirmed.origin, "iata:PNQ")

    async def test_comparison_keeps_provider_rows_and_unavailable_fares_separate(self):
        class Backend:
            async def execute(self, request, _):
                rail = request.tool == "search_trains"
                kind = "rail_schedule" if rail else "flight_schedule"
                source = TravelSource(provider="railradar" if rail else "aviationstack", data_type=kind,
                                      retrieved_at=REFERENCE)
                card = TravelCard(service_number="12951" if rail else "AI120", name="Schedule",
                                  origin=request.origin, destination=request.destination,
                                  duration_minutes=500 if rail else 120, passengers=request.passengers)
                return ToolResult(tool=request.tool, simulated=False, cards=[card], source=source)

        registry = Registry()
        room = TravelDialogue("room", registry, Dispatcher(Backend(), registry=registry))
        await consume(room, 1, "Find flights from Mumbai to Pune December 15 for two passengers.")
        pending = await consume(room, 2, "What about trains? Compare between train and flight.")
        self.assertEqual(pending.clarification.slot, "origin")
        self.assertIn("Mumbai", pending.clarification.question)
        self.assertFalse(pending.comparison_arguments)
        result = await consume(room, 3, "CSMT.")
        self.assertEqual(set(result.comparison_results), {"air", "rail"})
        self.assertEqual(result.comparison_arguments["air"].origin, "iata:BOM")
        self.assertEqual(result.comparison_arguments["rail"].origin, "rail:CSMT")
        self.assertTrue(all(req.passengers == 2 for req in result.comparison_arguments.values()))
        self.assertIsNone(result.tool_arguments)
        agent = VoiceAgent(registry, None, concise=True)
        record = agent.remember(result)
        reply = await agent.prepare(result, lambda: True, record, lambda *_args, **_kwargs: None)
        self.assertIn("can't compare ticket prices", reply.display)
        self.assertEqual([group["source"]["provider"] for group in record["comparison_groups"]],
                         ["aviationstack", "railradar"])
        self.assertEqual(room.state.active_search_generation_id, 3)
        cheaper = await consume(room, 4, "The cheaper one.")
        self.assertEqual(cheaper.clarification.slot, "selection")
        self.assertIsNone(cheaper.referenced_result)
        self.assertFalse(cheaper.comparison_arguments)
        first = await consume(room, 5, "The first one.")
        self.assertEqual(first.clarification.question, "Which mode's first result do you mean?")
        selected = await consume(room, 6, "The train.")
        self.assertEqual(selected.referenced_result.service_number, "12951")
        self.assertFalse(selected.comparison_arguments)

    async def test_date_question_targets_missing_month_in_an_initial_request(self):
        room = TravelDialogue("room")
        pending = await consume(room, 1, "Find flights from Pune to Bhopal on the fifteenth.")
        self.assertEqual(pending.clarification.question, "Which month?")
        result = await consume(room, 2, "December.")
        self.assertEqual(result.tool_arguments.travel_date.isoformat(), "2026-12-15")
        self.assertEqual(result.tool_arguments.origin, "iata:PNQ")
        self.assertEqual(result.tool_arguments.destination, "iata:BHO")

    async def test_reject_confirmation_and_follow_reference_without_dispatching_a_booking(self):
        room = TravelDialogue("room")
        await consume(room, 1, "Find trains from Mumbai to Bhopal Junction tomorrow.")
        await consume(room, 2, "Mumbai CSMD.")
        rejected = await consume(room, 3, "No.")
        self.assertIsNone(rejected.tool_arguments)
        self.assertEqual(rejected.clarification.slot, "origin")
        chosen = await consume(room, 4, "Mumbai Central.")
        self.assertEqual(chosen.validated_slots.origin, "rail:MMCT")
        reference = await consume(room, 5, "The first one.")
        self.assertTrue(reference.referenced_simulated)
        self.assertIsNotNone(reference.referenced_result)
        self.assertIsNone(reference.tool_arguments)
        self.assertEqual(room.state.active_search_generation_id, 4)
