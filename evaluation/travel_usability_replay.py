"""Reproduce the reported conversation as deterministic typed turns."""
import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace

from travel_intelligence.dialogue import Clarification, TravelDialogue
from travel_intelligence.parsing import IST

PROMPTS = (
    "I want a flight from Pune tomorrow.", "Bhopal Airport.", "Actually, make it three passengers.",
    "They are here.", "Make it an evening flight.", "My budget is 3000 per passenger, is that possible?",
    "Find a new flight from Pune to Bhopal tomorrow.", "Mujhe kal Pune se Indore jaana hai, flight se.",
    "Change destination to Delhi.", "Change destination to Mumbai.", "Yes, that only.",
    "Change destination to Chhatrapati Shivaji Maharaj Airport.",
)


async def replay():
    room = TravelDialogue("typed")
    now = datetime(2026, 12, 10, 12, tzinfo=IST)
    rows = []
    for n, text in enumerate(PROMPTS, 1):
        if n == 11:
            # Controlled single-candidate confirmation after ambiguous speech.
            room.state.pending_clarification = Clarification(slot="destination", question="Do you mean Mumbai Airport?",
                                                              options=["iata:BOM"])
        turn = SimpleNamespace(session_id="typed", turn_id=n, generation_id=n, transcript=text, repairs=())
        solved = await room.consume(turn, lambda: True, now)
        rows.append(dict(text=text, intent=solved.effective_intent, slots=solved.validated_slots.model_dump(mode="json", exclude_none=True),
                         clarification=solved.clarification.slot if solved.clarification else None,
                         tool=solved.tool_arguments.tool if solved.tool_arguments else None, error=solved.error,
                         simulated=solved.tool_result.simulated if solved.tool_result else None))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(replay()), ensure_ascii=False, indent=2)+"\n")
