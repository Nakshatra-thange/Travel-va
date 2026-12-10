"""Replay the reported Guwahati exchange without making travel API calls."""

import argparse
import asyncio
from datetime import datetime
from inspect import signature
import json
from pathlib import Path
from types import SimpleNamespace

from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.registry import Registry
from travel_intelligence.tools import Dispatcher, MockTravel, ToolResult
from voice_agent.render import GroundedRenderer

PROMPTS = ("I'd like to book a flight from Delhi to Guwahati.", "On 18th of December.",
           "Can you check trains from Delhi to Guwahati?", "Dalli Junction.", "Yes.",
           "Guwahati railway station.")
REFERENCE = datetime.fromisoformat("2026-12-10T12:00:00+05:30")


class RateLimitedFlight(MockTravel):
    async def execute(self, request, now):
        if request.tool == "search_flights":
            return ToolResult(tool=request.tool, simulated=False, error="rate_limit", source={
                "provider": "aviationstack", "data_type": "unavailable", "retrieved_at": now})
        return await super().execute(request, now)


async def replay():
    events = []
    traces = []
    registry = Registry()
    options = {"debug": lambda name, **fields: events.append({"event": name, **fields})} if (
        "debug" in signature(TravelDialogue).parameters) else {}
    room = TravelDialogue("guwahati-replay", registry, Dispatcher(RateLimitedFlight(registry)), **options)
    renderer = GroundedRenderer(registry)
    for index, transcript in enumerate(PROMPTS, 1):
        before = room.state.model_dump(mode="json", exclude_none=True)
        turn = SimpleNamespace(session_id="guwahati-replay", turn_id=index, generation_id=index,
                               transcript=transcript, repairs=())
        result = await room.consume(turn, lambda: True, REFERENCE)
        reply = renderer.render(result, "en", concise=True)
        traces.append({"turn": index, "user": transcript, "before": before,
                       "extraction": result.extraction.model_dump(mode="json", exclude_none=True),
                       "after": result.dialogue_state.model_dump(mode="json", exclude_none=True),
                       "provider_error": result.error,
                       "dispatch": result.tool_arguments.model_dump(mode="json") if result.tool_arguments else None,
                       "display": reply.display, "spoken": reply.speech})
    return {"reference": REFERENCE.isoformat(), "source": "reported typed transcript with injected HTTP outcome",
            "turns": traces, "consent_trace_example": events}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(replay()), ensure_ascii=False, indent=2)+"\n")
