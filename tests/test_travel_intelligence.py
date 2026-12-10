import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest

from pydantic import ValidationError

from travel_intelligence.dialogue import LiveTravel, TravelDialogue
from travel_intelligence.parsing import IST, classify, extract
from travel_intelligence.registry import Entity, Registry, catalog, phonetic_similarity
from travel_intelligence.tools import Dispatcher, MockTravel, Request, ToolFailure

REFERENCE = datetime(2026, 12, 10, 9, tzinfo=IST)
RAIL = "Find trains from Pune Junction to Mumbai Central tomorrow"
AIR = "Find flights from Pune Airport to Delhi Airport tomorrow"


def turn(text, number=1, room="sample", **fields):
    return SimpleNamespace(session_id=room, turn_id=number, generation_id=number,
                           transcript=text, repairs=(), **fields)


class RegistryTests(unittest.TestCase):
    def test_ids_are_unique_and_facts_have_sources(self):
        records = list(catalog())
        self.assertGreaterEqual(len({row.id for row in records}), 36)
        self.assertTrue(all(row.source.startswith("https://") for row in records))
        with self.assertRaisesRegex(ValueError, "Duplicate ID"):
            Registry([*records, records[0]])

    def test_alias_collision_preserved_and_type_restricted(self):
        station = Entity("rail:DEMO", "Demo railway stop", "station", "pune", ("Shared Demo",), "example")
        airport = Entity("iata:DEM", "Demo Airport", "airport", "pune", ("Shared Demo",), "example")
        registry = Registry([*catalog(), station, airport])
        both = registry.resolve("Shared Demo")
        self.assertIsNone(both.selected)
        self.assertEqual({c.id for c in both.candidates}, {station.id, airport.id})
        self.assertEqual(registry.resolve("Shared Demo", kind="station").selected, station.id)

    def test_identifier_does_not_fall_back_to_matching_wrong_type(self):
        registry = Registry()
        self.assertIsNone(registry.resolve("rail:ADI", kind="airport").selected)
        self.assertIsNone(registry.resolve("rail:ZZZZ", kind="station").selected)
        self.assertEqual(registry.resolve("Mumbai", kind="station").selected, "city:mumbai")
        self.assertEqual(registry.resolve("Bollywood Hollywood").selected, None)

    def test_ipa_weighted_confusion(self):
        self.assertGreater(phonetic_similarity("kəsər", "kasər"), phonetic_similarity("kəsər", "ktsər"))


class ParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = Registry()

    def read(self, text, reference=REFERENCE):
        return extract(text, self.registry, reference)

    def test_number_phrases_use_paise_and_preserve_values(self):
        for phrase, expected in (("dedh hazaar", 150000), ("saadhe teen hazaar", 350000),
                                 ("Fifteen thousand", 1500000), ("Fifty thousand", 5000000),
                                 ("एक हज़ार सात सौ पचास", 175000)):
            with self.subTest(phrase):
                parsed = self.read("budget " + phrase)
                self.assertEqual(parsed.slots.budget_paise, expected)
                self.assertEqual(parsed.evidence["budget_paise"], phrase)

    def test_budget_alternatives_and_foreign_currency_are_explicit(self):
        self.assertIn("budget_paise", self.read("budget 15000 or 50000").issues)
        parsed = self.read("budget USD 1500")
        self.assertEqual(parsed.slots.currency, "USD")
        self.assertIn("currency", parsed.issues)

    def test_dates_and_time_context_are_explicit(self):
        parsed = self.read("Travel 16th January at 7:00 in the evening")
        self.assertEqual(parsed.slots.travel_date.isoformat(), "2027-01-16")
        self.assertEqual(parsed.slots.departure_time, "19:00")
        self.assertIn("departure_time", self.read("8:00 बजे").issues)
        self.assertIn("travel_date", self.read("train on 30 February").issues)
        self.assertEqual(self.read("Agle Tuesday").slots.travel_date.isoformat(), "2026-12-15")
        with self.assertRaises(ValueError):
            self.read("tomorrow", datetime(2026, 12, 10))

    def test_natural_dates_in_english_hindi_and_hinglish(self):
        for expected, phrases in {
            "2026-12-15": ("15th of December", "December fifteenth", "15 December", "On December 15",
                           "Fifteenth December", "Yeah, 15th of December", "Pandrah December",
                           "December ki pandrah tareekh", "15 दिसंबर", "पंद्रह दिसंबर", "१५ दिसम्बर", "15/12/2026",
                           "Find a flight from Pune to Bhopal on the fifteenth of December"),
            "2026-12-11": ("Tomorrow", "Kal"),
            "2026-12-12": ("Day after tomorrow", "Parso", "This Saturday"),
            "2026-12-13": ("In three days", "तीन दिन बाद"),
            "2026-12-14": ("Next Monday",),
        }.items():
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    parsed = self.read(phrase)
                    self.assertEqual(parsed.slots.travel_date.isoformat(), expected)
                    self.assertFalse(parsed.issues)
        parsed = self.read("Find flight on 15 December from Pune to Bhopal")
        self.assertIsNone(parsed.slots.flight_number)
        parsed = self.read("Find trains from Pune to Bhopal day after tomorrow")
        self.assertEqual(parsed.slots.destination, "Bhopal")
        self.assertEqual(parsed.slots.travel_date.isoformat(), "2026-12-12")

    def test_date_boundaries_past_and_ambiguous_dates(self):
        for phrase in ("31 November", "29 February 2027", "December 9 2026", "yesterday",
                       "15/12/26", "On the 15th", "December 15 or December 16"):
            with self.subTest(phrase=phrase):
                self.assertIn("travel_date", self.read(phrase).issues)
        self.assertEqual(self.read("December 9").slots.travel_date.isoformat(), "2027-12-09")
        self.assertEqual(self.read("29 February").slots.travel_date.isoformat(), "2028-02-29")
        for ref, phrase, expected in [
            (datetime(2026, 12, 31, 23, tzinfo=IST), "tomorrow", "2027-01-01"),
            (datetime(2027, 1, 31, 23, tzinfo=IST), "day after tomorrow", "2027-02-02"),
            (datetime(2028, 2, 28, 23, tzinfo=IST), "tomorrow", "2028-02-29"),
            (datetime.fromisoformat("2026-12-10T20:00:00+00:00"), "tomorrow", "2026-12-12"),
        ]:
            self.assertEqual(self.read(phrase, ref).slots.travel_date.isoformat(), expected)

    def test_breakdown_correction_and_identifier_distinction(self):
        parsed = self.read("Do adults aur ek child")
        self.assertEqual((parsed.slots.adults, parsed.slots.children, parsed.slots.passengers), (2,1,3))
        self.assertEqual(self.read("Do tickets nahi, teen tickets").slots.passengers, 3)
        self.assertEqual(self.read("refund for PNR 0192384756").slots.pnr, "0192384756")
        self.assertEqual(classify("refund for PNR 0192384756").name, "refund_query")
        self.assertEqual(self.read("running status for train 12951").slots.train_number, "12951")


class DialogueTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, dialogue, text, number=1, **fields):
        return await dialogue.consume(turn(text, number, dialogue.state.session_id, **fields),
                                      lambda: True, REFERENCE)

    async def test_origin_only_correction_preserves_destination_budget_and_date(self):
        dialogue = TravelDialogue("sample")
        first = await self.ask(dialogue, RAIL + " budget 5000")
        second = await self.ask(dialogue, "Actually Pune nahi, Jaipur Junction se", 2)
        self.assertEqual(second.validated_slots.origin, "rail:JP")
        for field in ("destination", "travel_date", "budget_paise"):
            self.assertEqual(getattr(second.validated_slots, field), getattr(first.validated_slots, field))
        self.assertIsNotNone(second.tool_arguments)

    async def test_city_clarifies_and_station_reply_reuses_route(self):
        dialogue = TravelDialogue("sample")
        first = await self.ask(dialogue, "Find trains from Mumbai to Pune Junction tomorrow")
        self.assertEqual(first.clarification.slot, "origin")
        self.assertIn("rail:MMCT", first.clarification.options)
        self.assertIsNone(first.tool_arguments)
        second = await self.ask(dialogue, "Mumbai Central", 2)
        self.assertEqual(second.tool_arguments.origin, "rail:MMCT")
        self.assertEqual(second.tool_arguments.destination, "rail:PA")

    async def test_unclassified_trip_retains_route_until_mode_known(self):
        dialogue = TravelDialogue("sample")
        first = await self.ask(dialogue, "Mujhe kal Mumbai se Delhi jaana hai, budget 5000")
        self.assertEqual(first.clarification.slot, "intent")
        corrected = await self.ask(dialogue, "Actually Mumbai nahi, Pune se", 2)
        self.assertEqual(corrected.validated_slots.origin, "city:pune")
        third = await self.ask(dialogue, "Flight please", 3)
        self.assertEqual(third.tool_arguments.origin, "iata:PNQ")
        self.assertEqual(third.tool_arguments.destination, "iata:DEL")
        self.assertEqual(third.validated_slots.budget_paise, 500000)

    async def test_reset_and_intent_change_drop_old_slots(self):
        dialogue = TravelDialogue("sample")
        await self.ask(dialogue, AIR)
        pnr = await self.ask(dialogue, "Check PNR 4321239876", 2)
        self.assertIsNone(pnr.validated_slots.origin)
        self.assertEqual(pnr.tool_arguments.tool, "get_pnr_status")
        reset = await self.ask(dialogue, "Start over", 3)
        self.assertIsNone(reset.validated_slots.pnr)
        self.assertIsNone(reset.dialogue_state.last_tool_result)

    async def test_unsupported_and_partial_turns_do_not_execute(self):
        dialogue = TravelDialogue("sample")
        first = await self.ask(dialogue, AIR)
        partial = await self.ask(dialogue, "Actually from Mumbai Airport", 2, used_partial=True)
        self.assertEqual(partial.clarification.slot, "transcript")
        self.assertEqual(partial.validated_slots.origin, "iata:PNQ")
        self.assertEqual(partial.dialogue_state.provisional["origin"], "Mumbai Airport")
        self.assertIsNone(partial.tool_arguments)
        unsupported = await self.ask(dialogue, "Weather today", 3)
        self.assertEqual(unsupported.validated_slots.travel_date, first.validated_slots.travel_date)
        self.assertIsNone(unsupported.tool_arguments)

    async def test_passenger_breakdown_updates_count_and_conflict_blocks(self):
        dialogue = TravelDialogue("sample")
        first = await self.ask(dialogue, AIR + " for two adults")
        self.assertEqual(first.tool_arguments.passengers, 2)
        second = await self.ask(dialogue, "Actually 3 passengers, 2 adults and 2 children", 2)
        self.assertIsNone(second.tool_arguments)
        self.assertEqual(second.clarification.slot, "passengers")

    async def test_generation_and_session_ownership(self):
        dialogue = TravelDialogue("sample")
        await self.ask(dialogue, AIR, 3)
        self.assertIsNone(await self.ask(dialogue, RAIL, 2))
        self.assertIsNone(await dialogue.consume(turn(RAIL, 4, "other"), lambda: True, REFERENCE))
        self.assertEqual(dialogue.state.intent, "search_flights")
        self.assertIsNone(await dialogue.consume(turn(RAIL, 4), lambda: False, REFERENCE))

    async def test_result_callback_is_scoped_to_the_current_generation(self):
        results = []
        delivered = asyncio.Event()

        def capture(result):
            results.append(result)
            delivered.set()

        live = LiveTravel(on_result=capture)
        live.open("sample")
        live.commit(turn(AIR), lambda: True)
        await asyncio.wait_for(delivered.wait(), 2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].committed_transcript, AIR)
        self.assertEqual(results[0].tool_arguments.origin, "iata:PNQ")
        self.assertEqual(results[0].generation_id, 1)
        live.close("sample")

    async def test_interruption_cancels_only_own_generation(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        live = LiveTravel()
        live.open("sample")

        class Backend:
            async def execute(self, request, now):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

        live.dialogues["sample"].dispatcher = Dispatcher(Backend())
        live.commit(turn(AIR), lambda: True)
        await asyncio.wait_for(entered.wait(), 2)
        live.interrupt(SimpleNamespace(session_id="sample", generation_id=2))
        self.assertIn("sample", live.tasks)
        live.interrupt(SimpleNamespace(session_id="sample", generation_id=1))
        await asyncio.wait_for(cancelled.wait(), 2)
        await asyncio.sleep(0)
        self.assertIsNone(live.snapshot("sample", lambda _: True))
        live.close("sample")
        self.assertNotIn("sample", live.dialogues)


class MockToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_locations_are_blocked_before_backend(self):
        class Unreachable:
            async def execute(self, request, now):
                raise AssertionError("backend should not execute")
        request = Request(tool="search_flights", origin="city:pune", destination="iata:DEL",
                          travel_date="2026-12-12")
        result = await Dispatcher(Unreachable()).run(request, REFERENCE, lambda: True)
        self.assertEqual((result.error, result.attempts), ("invalid_location", 0))
        with self.assertRaises(ValidationError):
            Request(tool="search_trains", origin="rail:PA", destination="rail:MMCT",
                    travel_date="2026-12-12", passengers=1, adults=2)

    async def test_pairing_and_budget_filter(self):
        registry = Registry()
        request = Request(tool="search_flights", origin="iata:PNQ", destination="iata:DEL",
                          travel_date="2026-12-12", return_date="2026-12-17", passengers=2,
                          budget_paise=1700000, departure_time="12:00", departure_relation="after")
        result = await Dispatcher(MockTravel(registry)).run(request, REFERENCE, lambda: True)
        self.assertTrue(result.offers)
        by_id = {offer.id:offer for offer in result.offers}
        for offer in result.offers:
            self.assertGreaterEqual(offer.departure.hour, 12)
            self.assertTrue(offer.paired_offer_ids)
            for partner in offer.paired_offer_ids:
                self.assertLessEqual(offer.fare_paise + by_id[partner].fare_paise, request.budget_paise)

    async def test_one_retry_for_rate_limit_and_stale_result_is_discarded(self):
        backend = MockTravel(Registry())
        request = Request(tool="get_pnr_status", pnr="4321239876")
        attempts = []
        current = True

        class Delayed:
            async def execute(self, request, now):
                nonlocal current
                attempts.append(1)
                if len(attempts)==1:
                    raise ToolFailure("rate_limit")
                current = False
                return await backend.execute(request, now)
        result = await Dispatcher(Delayed()).run(request, REFERENCE, lambda: current)
        self.assertEqual(result.error, "stale_generation")
        self.assertEqual(len(attempts), 2)
        self.assertIsNone(result.detail)


class RouteBoundaryTests(unittest.TestCase):
    def test_route_does_not_swallow_multilingual_requests_or_relative_date(self):
        registry = Registry()
        now = REFERENCE
        for text, destination in (
            ("कल दिल्ली एयरपोर्ट से बेंगलुरु एयरपोर्ट के लिए फ्लाइट दिखाओ", "बेंगलुरु एयरपोर्ट"),
            ("Kal Hyderabad Airport se Chennai Airport ki flight batao", "Chennai Airport"),
            ("Pune Junction se Mumbai Central train dikhao", "Mumbai Central"),
            ("Find flights from Pune Airport to Chennai Airport the day after tomorrow", "Chennai Airport"),
            ("Find trains from Pune Junction to Mumbai Central yesterday", "Mumbai Central"),
        ):
            with self.subTest(text=text):
                self.assertEqual(extract(text, registry, now).slots.destination, destination)
        self.assertIsNone(extract("कल मुंबई से ट्रेन दिखाओ", registry, now).slots.destination)
        self.assertIn("travel_date", extract("Find flights from Pune to Delhi yesterday", registry, now).issues)
