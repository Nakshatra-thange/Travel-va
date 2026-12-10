from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from travel_intelligence.dialogue import Clarification, TravelDialogue
from travel_intelligence.parsing import IST
from travel_intelligence.providers import LiveProviders, classify_failure
from travel_intelligence.registry import Registry
from travel_intelligence.tools import Dispatcher, Request, ToolResult
from voice_agent.providers import FallbackSynthesizer, ProviderError
from voice_agent.render import GroundedRenderer

NOW = datetime(2026, 12, 10, 12, tzinfo=IST)


class DialogueTests(unittest.IsolatedAsyncioTestCase):
    async def consume(self, room, i, text):
        return await room.consume(SimpleNamespace(session_id="sample", turn_id=i, generation_id=i,
                                                   transcript=text, repairs=()), lambda: True, NOW)

    async def test_budget_corrections_and_unrelated_turn_preserve_context(self):
        room = TravelDialogue("sample")
        prompts = ("Find a flight from Pune to Bhopal tomorrow.", "Actually three passengers.",
                   "They are here.", "Evening flight.", "My budget is 3000 per passenger, is that possible?",
                   "Increase budget to 3500.", "Total budget is 10000 rupees.", "Change destination to Mumbai.",
                   "Find a new flight from Pune to Indore tomorrow.")
        results = [await self.consume(room, i, text) for i, text in enumerate(prompts, 1)]
        self.assertIsNone(results[2].tool_arguments)
        self.assertEqual(results[2].effective_intent, "search_flights")
        self.assertEqual(results[4].tool_arguments.budget_paise, 300000)
        self.assertTrue(results[4].tool_arguments.budget_per_person)
        self.assertTrue(results[5].tool_arguments.budget_per_person)
        self.assertFalse(results[6].tool_arguments.budget_per_person)
        self.assertEqual(results[7].tool_arguments.destination, "iata:BOM")
        self.assertEqual(results[7].tool_arguments.passengers, 3)
        self.assertEqual(results[7].tool_arguments.departure_time, "evening")
        self.assertIsNone(results[8].validated_slots.budget_paise)
        self.assertIsNone(results[8].validated_slots.departure_time)

    async def test_confirmation_requires_exactly_one_candidate(self):
        for options in (["iata:BOM"], ["iata:BOM", "iata:DEL"]):
            room = TravelDialogue("sample")
            first = await self.consume(room, 1, "I want a flight from Pune tomorrow")
            self.assertEqual(first.clarification.slot, "destination")
            room.state.pending_clarification = Clarification(slot="destination", question="Do you mean Mumbai?",
                                                             options=options, generation_id=1)
            answer = await self.consume(room, 2, "Yes, that only.")
            if len(options) == 1:
                self.assertEqual(answer.tool_arguments.destination, "iata:BOM")
            else:
                self.assertIsNone(answer.tool_arguments)
                self.assertEqual(answer.clarification.options, options)

    def test_mumbai_aliases(self):
        registry = Registry()
        for alias in ("BOM", "Bombay Airport", "Chhatrapati Shivaji Airport",
                      "Chhatrapati Shivaji Maharaj Airport", "Chhatrapati Shivaji Maharaj International Airport"):
            self.assertEqual(registry.resolve(alias, kind="airport").selected, "iata:BOM")


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_future_cards_verify_route_and_do_not_add_fare_or_seats(self):
        registry = Registry()
        backend = LiveProviders(registry, "air", "rail")
        request = Request(tool="search_flights", origin="iata:BOM", destination="iata:DEL",
                          travel_date="2026-12-11", passengers=3, budget_paise=300000, budget_per_person=True)
        row = {"flight":{"iataNumber":"AI123"}, "departure":{"iataCode":"BOM","scheduledTime":"06:30"},
               "arrival":{"iataCode":"DEL","scheduledTime":"08:30"}, "airline":{"name":"Air India"}}
        wrong = row | {"arrival":{"iataCode":"BLR","scheduledTime":"08:30"}}
        wrong_day = row | {"weekday":"4", "flight":{"iataNumber":"AI456"}}
        try:
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data":[row,wrong,wrong_day]}) as get:
                result = await Dispatcher(backend).run(request, NOW, lambda: True)
                self.assertEqual(get.call_args.args[0], "flightsFuture")
            self.assertFalse(result.simulated)
            self.assertEqual(result.source.data_type, "flight_schedule")
            self.assertEqual([card.service_number for card in result.cards], ["AI123"])
            self.assertIsNone(result.cards[0].total_fare_paise)
            self.assertIsNone(result.cards[0].arrival)
            self.assertEqual(result.cards[0].arrival_local_time, "08:30")
            room = TravelDialogue("sample", registry, Dispatcher(backend))
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data":[row]}):
                reply_input = await DialogueTests.consume(self, room, 1,
                    "Find flights from Mumbai to Delhi tomorrow under 3000 rupees per passenger.")
            reply = GroundedRenderer(registry).render(reply_input, "en", concise=True)
            self.assertIn("Fare unavailable", reply.display)
            self.assertIn("noted your budget", reply.speech[0])
        finally:
            await backend.close()

    async def test_rail_station_day_offsets_and_stale_rejection(self):
        backend = LiveProviders(Registry(), "air", "rail")
        request = Request(tool="search_trains", origin="rail:MMCT", destination="rail:NDLS", travel_date="2026-12-11")
        row = {"train":{"number":"12951","name":"Rajdhani Express"},
               "from":{"code":"MMCT","departure":"23:30","day":1},
               "to":{"code":"NDLS","arrival":"06:30","day":2}}
        try:
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data":{"trains":[row]}}):
                result = await Dispatcher(backend).run(request, NOW, lambda: True)
                self.assertEqual(result.cards[0].arrival.day, 12)
                self.assertEqual(result.cards[0].duration_minutes, 420)
                self.assertEqual(result.source.data_type, "rail_schedule")
            current = iter((True, True, False))
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data":{"trains":[row]}}):
                stale = await Dispatcher(backend).run(request, NOW, lambda: next(current))
            self.assertEqual(stale.error, "stale_generation")
            self.assertFalse(stale.cards)
            self.assertFalse(stale.simulated)
        finally:
            await backend.close()

    async def test_restricted_future_returns_provider_error_and_never_tracking(self):
        from travel_intelligence.tools import ToolFailure

        backend = LiveProviders(Registry(), "air", "rail")
        request = Request(tool="search_flights", origin="iata:BOM", destination="iata:DEL", travel_date="2026-12-11")
        try:
            with patch("travel_intelligence.providers.JsonProvider.get", side_effect=ToolFailure("subscription_restricted")) as get:
                result = await Dispatcher(backend).run(request, NOW, lambda: True)
                self.assertEqual(get.call_count, 1)
                self.assertEqual(get.call_args.args[0], "flightsFuture")
            self.assertEqual(result.error, "unsupported_future")
            self.assertFalse(result.simulated)
            self.assertFalse(result.cards)
        finally:
            await backend.close()

    def test_classify_auth_limits_and_bad_provenance(self):
        self.assertEqual(classify_failure(403, {"error":{"code":"PLAN_UPGRADE_REQUIRED"}}, "10"),
                         "subscription_restricted")
        self.assertEqual(classify_failure(429, {}, "0"), "quota_exhausted")
        self.assertEqual(classify_failure(429, {}, "10"), "rate_limit")
        self.assertEqual(classify_failure(401, {}, None), "invalid_credentials")
        with self.assertRaises(ValueError):
            ToolResult(tool="search_flights", simulated=False)


class VoiceRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_pre_audio_retry_and_no_local_voice(self):
        class Failed:
            sample_rate = 24000
            calls = 0
            async def audio(self, parts, language):
                self.calls += 1
                if self.calls == 1:
                    raise TimeoutError()
                yield b"\x01\x00"
                raise ProviderError("tts_closed_without_final")
        primary = Failed()
        synth = FallbackSynthesizer(primary, retry_transient=True)
        audio = synth.audio(("hello",), "en")
        self.assertEqual(await anext(audio), b"\x01\x00")
        with self.assertRaises(ProviderError):
            await anext(audio)
        self.assertEqual(primary.calls, 2)
        self.assertIsNone(synth.fallback)
