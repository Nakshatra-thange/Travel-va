import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from travel_intelligence.dialogue import Clarification, LiveTravel, TravelDialogue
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

    async def test_pune_station_aliases_in_train_context(self):
        for alias in ("Pune", "PUNE", "Pune Railway Station", "Pune Station", "Pune Junction",
                      "Pune Jn", "Poona Junction", "पुणे रेलवे स्टेशन", "पुणे रेल्वे स्टेशन"):
            with self.subTest(alias=alias):
                result = await self.consume(TravelDialogue("sample"), 1,
                                            f"Find trains from {alias} to New Delhi Railway Station tomorrow.")
                self.assertIsNotNone(result.tool_arguments)
                self.assertEqual(result.tool_arguments.origin, "rail:PA")
        self.assertEqual(Registry().public_code("rail:PA"), "PUNE")

    async def test_mode_switch_keeps_common_slots_and_resolves_specific_station(self):
        room = TravelDialogue("sample")
        await self.consume(room, 1, "Find an evening business class flight from Pune to Bhopal tomorrow for three passengers.")
        await self.consume(room, 2, "Budget 5000 rupees per passenger.")
        switched = await self.consume(room, 3, "Can you also check trains?")
        self.assertEqual(switched.validated_slots.origin, "rail:PA")
        self.assertEqual(switched.validated_slots.passengers, 3)
        self.assertEqual(switched.validated_slots.budget_paise, 500000)
        self.assertTrue(switched.validated_slots.budget_per_person)
        self.assertEqual(switched.validated_slots.travel_date.isoformat(), "2026-12-11")
        self.assertIsNone(switched.validated_slots.travel_class)
        self.assertIsNone(switched.validated_slots.departure_time)
        self.assertEqual(switched.clarification.slot, "destination")
        self.assertEqual(set(switched.clarification.options), {"rail:BPL", "rail:RKMP"})
        resolved = await self.consume(room, 4, "Bhopal Junction")
        self.assertEqual(resolved.tool_arguments.destination, "rail:BPL")
        ac = await self.consume(room, 5, "AC 3 Tier please.")
        self.assertEqual(ac.tool_arguments.travel_class, "3ac")
        self.assertTrue(ac.tool_result.offers)
        self.assertTrue(all(row.travel_class == "3ac" for row in ac.tool_result.offers))
        reply = GroundedRenderer(room.registry).render(ac, "en", concise=True)
        self.assertIn("simulated AC 3 Tier", reply.speech[0])
        self.assertNotIn(ac.tool_result.offers[0].service_number, reply.speech[0])
        reverse = await self.consume(room, 6, "Check flights instead.")
        self.assertEqual((reverse.tool_arguments.origin, reverse.tool_arguments.destination), ("iata:PNQ", "iata:BHO"))
        self.assertEqual(reverse.tool_arguments.passengers, 3)
        self.assertIsNone(reverse.tool_arguments.travel_class)

    async def test_mumbai_rail_clarification_and_csmt(self):
        room = TravelDialogue("sample")
        ambiguous = await self.consume(room, 1, "Find trains from Pune to Mumbai tomorrow.")
        self.assertEqual(ambiguous.clarification.slot, "destination")
        self.assertTrue({"rail:MMCT", "rail:CSMT"}.issubset(ambiguous.clarification.options))
        confirmed = await self.consume(room, 2, "CSMT")
        self.assertEqual(confirmed.tool_arguments.destination, "rail:CSMT")
        self.assertEqual(confirmed.tool_arguments.origin, "rail:PA")
        dadar = await self.consume(TravelDialogue("sample"), 1, "Find trains from Pune to Dadar tomorrow.")
        self.assertEqual(set(dadar.clarification.options), {"rail:DR", "rail:DDR"})

    async def test_corrected_journey_is_visible_while_tool_is_pending(self):
        live = LiveTravel()
        live.open("sample")
        room = live.dialogues["sample"]
        await self.consume(room, 1, "Find flights from Pune to Bhopal tomorrow.")
        dispatch_started = asyncio.Event()
        finish = asyncio.Event()
        run = room.dispatcher.run

        async def delayed(*args):
            dispatch_started.set()
            await finish.wait()
            return await run(*args)

        with patch.object(room.dispatcher, "run", side_effect=delayed):
            live.commit(SimpleNamespace(session_id="sample", turn_id=2, generation_id=2,
                                        transcript="Change destination to Mumbai.", repairs=()), lambda: True)
            _, task = live.tasks["sample"]
            try:
                await asyncio.wait_for(dispatch_started.wait(), timeout=2)
                pending = live.snapshot("sample", lambda generation: generation == 2)
                self.assertTrue(pending["pending"])
                self.assertEqual(pending["journey_cities"], {"origin": "Pune", "destination": "Mumbai"})
                self.assertIsNone(live.snapshot("sample", lambda generation: generation == 1))
            finally:
                finish.set()
                await task
        self.assertNotIn("pending", live.snapshot("sample", lambda generation: generation == 2))

    async def test_natural_date_answer_preserves_flight_route_and_party(self):
        for answer in ("On 15th of December.", "Yeah, 15th of December.", "December ki pandrah tareekh"):
            with self.subTest(answer=answer):
                room = TravelDialogue("sample")
                first = await self.consume(room, 1, "I would like to book a flight from Pune to Bhopal for two passengers.")
                self.assertEqual(first.clarification.slot, "travel_date")
                result = await self.consume(room, 2, answer)
                self.assertEqual(result.tool_arguments.travel_date.isoformat(), "2026-12-15")
                self.assertEqual((result.tool_arguments.origin, result.tool_arguments.destination), ("iata:PNQ", "iata:BHO"))
                self.assertEqual(result.tool_arguments.passengers, 2)

        room = TravelDialogue("sample")
        await self.consume(room, 1, "Find flights from Pune to Bhopal.")
        month = await self.consume(room, 2, "December.")
        self.assertEqual(month.clarification.slot, "travel_date")
        day = await self.consume(room, 3, "On the 15th.")
        self.assertEqual(day.tool_arguments.travel_date.isoformat(), "2026-12-15")
        day = await self.consume(room, 4, "Actually, on the 16th.")
        self.assertEqual(day.tool_arguments.travel_date.isoformat(), "2026-12-16")

    async def test_station_and_airport_corrections_keep_other_canonical_endpoint(self):
        room = TravelDialogue("sample")
        initial = await self.consume(room, 1, "Find evening trains from Pune Junction to Bhopal Junction tomorrow for two passengers.")
        self.assertEqual(initial.tool_arguments.destination, "rail:BPL")
        await self.consume(room, 2, "AC 3 Tier, budget 5000 rupees.")
        changed = await self.consume(room, 3, "Actually make it from Mumbai to Bhopal.")
        self.assertEqual(changed.clarification.slot, "origin")
        self.assertEqual(changed.validated_slots.destination, "rail:BPL")
        self.assertIsNone(changed.dialogue_state.active_search_generation_id)
        ready = await self.consume(room, 4, "CSMT.")
        req = ready.tool_arguments
        self.assertEqual((req.origin, req.destination), ("rail:CSMT", "rail:BPL"))
        self.assertEqual((req.passengers, req.travel_class, req.budget_paise, req.departure_time),
                         (2, "3ac", 500000, "evening"))
        self.assertEqual(req.travel_date.isoformat(), "2026-12-11")

        room = TravelDialogue("sample")
        await self.consume(room, 1, "Find flights from Pune Airport to Bhopal tomorrow for two passengers.")
        changed = await self.consume(room, 2, "Actually make it from Mumbai to Bhopal.")
        self.assertEqual((changed.tool_arguments.origin, changed.tool_arguments.destination), ("iata:BOM", "iata:BHO"))
        self.assertEqual(changed.tool_arguments.passengers, 2)
        self.assertEqual(changed.tool_arguments.travel_date.isoformat(), "2026-12-11")

    async def test_acknowledgements_preserve_active_results_until_replacement(self):
        room = TravelDialogue("sample")
        search = await self.consume(room, 1, "Find flights from Pune to Bhopal tomorrow.")
        self.assertEqual(search.dialogue_state.active_search_generation_id, 1)
        for i, answer in enumerate(("Okay.", "Thank you.", "Cool.", "All right."), 2):
            ack = await self.consume(room, i, answer)
            self.assertIsNone(ack.tool_arguments)
            self.assertEqual(ack.dialogue_state.active_search_generation_id, 1)
        updated = await self.consume(room, 6, "Actually on December 15.")
        self.assertEqual(updated.dialogue_state.active_search_generation_id, 6)
        reset = await self.consume(room, 7, "Start over.")
        self.assertIsNone(reset.dialogue_state.active_search_generation_id)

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

    async def test_pune_provider_route_and_class_require_timetable_evidence(self):
        backend = LiveProviders(Registry(), "air", "rail")
        request = Request(tool="search_trains", origin="rail:PA", destination="rail:BPL",
                          travel_date="2026-12-11", travel_class="3ac")
        path = "trains/between/PUNE/BPL"
        row = {"from": {"code": "PUNE", "departure": "23:30", "day": 1},
               "to": {"code": "BPL", "arrival": "06:30", "day": 2}}
        rows = [row | {"train": {"number": num, "name": "Express"}} for num in ("12149", "12103", "11077")]
        rows[0]["train"]["availableClasses"] = ["SL"]
        rows[1]["train"]["availableClasses"] = ["3A", "2A"]
        try:
            with patch("travel_intelligence.providers.JsonProvider.get",
                       side_effect=[{"data": {"trains": rows}}, {"data": {"train": {}}}]) as get:
                result = await Dispatcher(backend).run(request, NOW, lambda: True)
                self.assertEqual([entry.args[0] for entry in get.call_args_list], [path, "trains/11077"])
                self.assertTrue(result.source.coverage_limited)
                self.assertEqual([(card.service_number, card.confirmed_class) for card in result.cards], [("12103", "3A")])
                self.assertEqual(result.cards[0].origin, "rail:PA")
                self.assertEqual(result.cards[0].origin_code, "PUNE")
                self.assertIsNone(result.cards[0].total_fare_paise)
            for data, expected in [(rows[:1], "no_matching_class"), (rows[2:], "class_unverified")]:
                with patch("travel_intelligence.providers.JsonProvider.get",
                           side_effect=[{"data": {"trains": data}}, {"data": {"train": {}}}]):
                    failed = await Dispatcher(backend).run(request, NOW, lambda: True)
                    self.assertEqual(failed.error, expected)
                    self.assertFalse(failed.cards)
                    self.assertFalse(failed.simulated)
        finally:
            await backend.close()

    async def test_goa_express_aliases_follow_service_origin_date(self):
        backend = LiveProviders(Registry(), "air", "rail")
        def row(number, arrive="19:10"):
            return {"train": {"number": number, "name": "Goa Express"},
                    "from": {"code": "PUNE", "departure": "04:30", "day": 2},
                    "to": {"code": "BPL", "arrival": arrive, "day": 2}}
        try:
            for travel_date, wanted, alias in [("2026-12-15", "12779", "17379"),
                                               ("2027-01-01", "12779", "17379"),
                                               ("2027-01-02", "17379", "12779")]:
                request = Request(tool="search_trains", origin="rail:PA", destination="rail:BPL",
                                  travel_date=travel_date)
                with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data": {
                    "trains": [row("17379"), row("12779"), row("12951")]}}):
                    result = await backend.execute(request, NOW)
                self.assertEqual({card.service_number for card in result.cards}, {wanted, "12951"})
                self.assertEqual(next(card.provider_aliases for card in result.cards if card.service_number == wanted), [alias])
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data": {
                "trains": [row("17379", "19:12"), row("12779")]}}):
                conflict = await backend.execute(request, NOW)
            self.assertEqual(len(conflict.cards), 2)
        finally:
            await backend.close()

    async def test_live_greeting_and_concise_grounded_train_reply(self):
        backend = LiveProviders(Registry(), "air", "rail")
        try:
            room = TravelDialogue("sample", backend.registry, Dispatcher(backend))
            renderer = GroundedRenderer(backend.registry)
            greeting = await DialogueTests.consume(self, room, 1, "Hi!")
            self.assertEqual(renderer.render(greeting, "en", concise=True).speech, ("Hi! Where would you like to travel?",))
            rows = [{"train": {"number": str(12340+i), "name": "Test Express"},
                     "from": {"code": "PUNE", "departure": "04:30", "day": 1},
                     "to": {"code": "BPL", "arrival": "19:10", "day": 1}} for i in range(4)]
            with patch("travel_intelligence.providers.JsonProvider.get", return_value={"data":{"trains": rows}}):
                result = await DialogueTests.consume(self, room, 2,
                                                      "Find trains from Pune to Bhopal Junction tomorrow.")
            self.assertEqual(renderer.render(result, "en", concise=True).speech,
                             ("I found four trains for tomorrow. Ticket prices aren't available.",))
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
