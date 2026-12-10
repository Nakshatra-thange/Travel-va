"""Opt-in generated speech, LiveKit, and one RailRadar dated route."""
import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import tempfile

from dotenv import dotenv_values

from evaluation import voice_integration as harness
from transport.config import ROOT
from travel_intelligence.dialogue import LiveTravel
from travel_intelligence.providers import LiveProviders

PROMPT = "Find trains from Mumbai Central to New Delhi Railway Station tomorrow."


def assess(_, browser, events, ends, failure):
    result = browser["travel"].get("1", {})
    tool = result.get("tool_result") or {}
    cards = tool.get("cards") or []
    source = tool.get("source") or {}
    decoded = any(row["first_ms"] is not None for row in browser["decoded"])
    checks = {
        "canonical_route": result.get("canonical_entities") == {"origin": "rail:MMCT", "destination": "rail:NDLS"},
        "real_timetable": bool(cards) and tool.get("simulated") is False and source.get("data_type") == "rail_schedule",
        "fare_label": bool(browser["progress"] and "Fare unavailable" in browser["progress"][0]),
        "rendered_card": bool(browser.get("cards")),
        "browser_audio": decoded,
        "one_commit": sum(row["event"] == "turn_committed" for row in events) == 1,
        "complete_playback": any(row["event"] == "voice_response_retired" and row["status"] == "complete" for row in events),
    }
    return {"fixture": PROMPT, "capture": "synthetic Chrome microphone using eSpeak NG",
            "asr": result.get("committed_transcript"), "passed": not failure and all(checks.values()),
            "failure": failure, "checks": checks, "card_count": len(cards), "provider": source.get("provider"),
            "provider_error": tool.get("error"), "browser_decoded": decoded}


async def run():
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    original = harness.server.create_app
    source = harness.INJECT

    def app(config, *, speech, voice_factory, **kwargs):
        speech.travel = LiveTravel(provider_factory=lambda registry: LiveProviders(
            registry, env["AVIATIONSTACK_API_KEY"], env["RAIL_RADAR_API_KEY"]))

        def voice(registry):
            agent = voice_factory(registry)
            agent.concise = True
            return agent

        return original(config, speech=speech, voice_factory=voice, **kwargs)

    harness.server.create_app = app
    harness.INJECT = source.replace("window.test.responses =",
                                   "window.test.cards = document.querySelectorAll('.travel-card').length; window.test.responses =")
    try:
        with tempfile.TemporaryDirectory(prefix="voice-a-travel-live-") as directory:
            result = await harness.run(Path(directory), ["rail"], scripts={"rail": (("en-in", PROMPT),)}, assess=assess)
        return result["rail"]
    finally:
        harness.server.create_app = original
        harness.INJECT = source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    logging.getLogger("livekit").setLevel(logging.CRITICAL)
    result = asyncio.run(run())
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(result)
    raise SystemExit(not result["passed"])
