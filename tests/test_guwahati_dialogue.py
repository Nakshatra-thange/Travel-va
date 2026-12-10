from datetime import datetime
from types import SimpleNamespace
import unittest

from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.providers import classify_failure
from travel_intelligence.registry import Registry
from travel_intelligence.tools import Dispatcher, MockTravel, ToolResult
from voice_agent.render import GroundedRenderer


NOW = datetime.fromisoformat("2026-12-10T12:00:00+05:30")


class GuwahatiDialogueTests(unittest.IsolatedAsyncioTestCase):
    async def test_origin_confirmation_keeps_unresolved_destination_after_provider_failure(self):
        class RateLimitedFlight(MockTravel):
            async def execute(self, request, now):
                if request.tool == "search_flights":
                    return ToolResult(tool=request.tool, error="rate_limit")
                return await super().execute(request, now)

        registry = Registry()
        events = []
        room = TravelDialogue("reported", registry, Dispatcher(RateLimitedFlight(registry)),
                              debug=lambda name, **data: events.append((name, data)))
        renderer = GroundedRenderer(registry)
        prompts = ("I'd like to book a flight from Delhi to Guwahati.", "On 18th of December.",
                   "Can you check trains from Delhi to Guwahati?", "Dalli Junction.", "Yes.",
                   "Guwahati railway station.")
        results = []
        for i, text in enumerate(prompts, 1):
            result = await room.consume(SimpleNamespace(session_id="reported", turn_id=i, generation_id=i,
                transcript=text, raw_history=[SimpleNamespace(raw=text)], repairs=()), lambda: True, NOW)
            self.assertEqual(result.dialogue_state.journey_cities, {"origin": "delhi", "destination": "guwahati"})
            results.append(result)
        first, limited, mode, offered, confirmed, final = results
        self.assertEqual(first.clarification.slot, "travel_date")
        self.assertEqual(limited.error, "rate_limit")
        live_failure = limited.model_copy(update={"tool_result": ToolResult(tool="search_flights",
            simulated=False, error="rate_limit", source={"provider": "aviationstack", "data_type": "unavailable",
                                                          "retrieved_at": NOW})})
        self.assertIn("rate-limited", renderer.render(live_failure, "en", concise=True).display)
        self.assertEqual(mode.clarification.question, "Which station in Delhi?")
        self.assertEqual(offered.clarification.options, ["rail:DLI"])
        self.assertEqual(confirmed.clarification.options, ["rail:GHY", "rail:KYQ"])
        self.assertIn("in Guwahati", renderer.render(confirmed, "en", concise=True).speech[0])
        self.assertEqual(confirmed.canonical_entities, {"origin": "rail:DLI"})
        self.assertEqual(confirmed.dialogue_state.last_update.values, {"origin": "rail:DLI"})
        self.assertEqual(final.tool_arguments.destination, "rail:GHY")
        self.assertEqual(final.tool_arguments.travel_date.isoformat(), "2026-12-18")
        traces = [row for event, row in events if event == "travel_dialogue_before_merge"]
        self.assertEqual(len(traces), 6)
        self.assertTrue(all(row["interpreter"]["outcome"] == "not_needed" for row in traces))
        self.assertEqual(traces[4]["raw_asr"], ["Yes."])
        self.assertEqual(traces[4]["before"]["journey_cities"]["destination"], "guwahati")
        completed = [row for event, row in events if event == "travel_dialogue_complete"]
        self.assertEqual(completed[1]["dispatch"]["destination"], "iata:GAU")

    async def test_mixed_confirmation_keeps_pending_candidate_without_selecting_it(self):
        room = TravelDialogue("reported")
        prompts = ("Find trains from Delhi to Guwahati on December 18.", "Dalli Junction.", "Yes, not one.")
        for i, text in enumerate(prompts, 1):
            result = await room.consume(SimpleNamespace(session_id="reported", turn_id=i, generation_id=i,
                transcript=text, repairs=()), lambda: True, NOW)
        self.assertEqual(result.clarification.slot, "origin")
        self.assertEqual(result.clarification.options, ["rail:DLI"])
        self.assertIsNone(result.validated_slots.origin)
        self.assertEqual(result.dialogue_state.journey_cities["destination"], "guwahati")
        self.assertEqual(result.validated_slots.travel_date.isoformat(), "2026-12-18")
        self.assertIsNone(result.tool_arguments)

    def test_gauhati_aliases_and_http_failure_categories(self):
        directory = Registry()
        for text in ("Guwahati", "Gauhati", "Guvahati", "गुवाहाटी"):
            self.assertEqual(directory.resolve(text, kind="station", stage="exact").selected, "city:guwahati")
        self.assertEqual({e.id for e in directory.locations("guwahati", "station")}, {"rail:GHY", "rail:KYQ"})
        self.assertEqual(directory.resolve("Borjhar Airport", kind="airport").selected, "iata:GAU")
        self.assertEqual(classify_failure(429, {"error": {"code": "rate_limit_reached"}}, None), "rate_limit")
        self.assertEqual(classify_failure(429, {"error": "Monthly quota exhausted."}, None), "quota_exhausted")
        self.assertEqual(classify_failure(429, {"error": {"code": "usage_limit_reached"}}, None), "quota_exhausted")
        self.assertEqual(classify_failure(403, {"error": {"code": "function_access_restricted"}}, None),
                         "subscription_restricted")
        self.assertEqual(classify_failure(401, {}, None), "invalid_credentials")
        self.assertEqual(classify_failure(400, {}, None), "invalid_request")
        self.assertEqual(classify_failure(404, {}, None), "no_availability")
