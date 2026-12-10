"""Matched Phase 7 local benchmarks and sample-clock endpointing simulations."""
import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path
import resource
import sys
from time import monotonic, process_time
from types import SimpleNamespace

from evaluation.turn_benchmark import SCENARIOS, frame, percentiles, score_case, summary
from evaluation.voice_benchmark import NOW, score
from perception.asr import Transcript
from perception.turns import TurnManager, TurnSettings
from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.registry import Registry
from travel_intelligence.speculation import SearchDraft
from travel_intelligence.tools import Dispatcher, MockTravel
from voice_agent.orchestrator import VoiceAgent

FLIGHT = "Find flights from Pune Airport to Delhi Airport tomorrow"
TRAIN = "Find trains from Pune Junction to Mumbai Central tomorrow"
CASES = (
    ("flight", FLIGHT, FLIGHT),
    ("flight", FLIGHT + " for two passengers", FLIGHT + " for two passengers"),
    ("flight", FLIGHT.replace("Pune", "Mumbai"), FLIGHT.replace("Pune", "Mumbai")),
    ("flight", FLIGHT.replace("tomorrow", "next Friday"), FLIGHT.replace("tomorrow", "next Friday")),
    ("flight", FLIGHT.replace("Delhi", "Bengaluru"), FLIGHT.replace("Delhi", "Bengaluru")),
    ("train", TRAIN, TRAIN),
    ("train", TRAIN + " for three passengers", TRAIN + " for three passengers"),
    ("train", TRAIN.replace("tomorrow", "next Monday"), TRAIN.replace("tomorrow", "next Monday")),
    ("train", TRAIN.replace("Mumbai Central", "New Delhi Railway Station"),
     TRAIN.replace("Mumbai Central", "New Delhi Railway Station")),
    ("changed", FLIGHT, FLIGHT + " for three passengers"),
    ("changed", FLIGHT, FLIGHT.replace("Delhi", "Bengaluru")),
    ("changed", TRAIN, TRAIN + " for two passengers"),
    ("clarification", "Find flights to Delhi Airport tomorrow", "Find flights to Delhi Airport tomorrow"),
    ("clarification", FLIGHT, "Find flights to Delhi Airport tomorrow"),
    ("general", "What is the baggage allowance?", "What is the baggage allowance?"),
    ("general", "Can I bring a bicycle?", "Can I bring a bicycle?"),
    ("pnr", "Check PNR 4123459876", "Check PNR 4123459876"),
    ("refund", "Calculate refund for PNR 4123459876", "Calculate refund for PNR 4123459876"),
    ("repair", "Actually three passengers", "Actually three passengers"),
    ("interrupt", FLIGHT, None),
)


def turns_at(provider_ms):
    rows = []
    for index, (category, first, pause, suffix) in enumerate(SCENARIOS):
        turns = []
        manager = TurnManager(f"trace-{index:02}", TurnSettings("fixed", 600), lambda *a, **kw: None, turns.append)
        manager.attach("mic")
        pending = []

        def tick(probability):
            frame(manager, probability)
            while pending and pending[0][0] <= manager.sample:
                _, transcript = pending.pop(0)
                manager.accept("mic", transcript)

        def speak(text):
            for _ in range(5 if category == "short" else max(8, len(text.split()) * 4)):
                tick(.92)
            manager.accept("mic", Transcript("partial", text))
            return manager.sample

        def finalize(text, end, token):
            # Model provider VAD plus constant post-VAD latency, not an API measurement.
            pending.append((end + 16*(provider_ms+500), Transcript("final", text, end_sample=end, event_id=token)))

        first_end = speak(first)
        segmented = suffix is None or pause >= provider_ms
        if segmented:
            finalize(first, first_end, "first")
        for _ in range(pause//32):
            tick(.04)
        resume = manager.sample
        end = first_end
        if suffix:
            end = speak(suffix)
            finalize(suffix if segmented else f"{first} {suffix}", end, "last")
        if category != "open":
            for _ in range(64):
                tick(.04)
        rows.append(score_case(manager.session_id, category, turns, [(first_end, resume)] if pause else [],
                               None if category == "open" else end))
    return {"summary": summary(rows), "cases": rows}


async def paired_case(index, case, delay, registry, speculate):
    category, partial, final = case
    calls, events = [], []
    owns = True

    class DelayedMock(MockTravel):
        async def execute(self, request, now):
            calls.append(request.tool)
            if delay:
                await asyncio.sleep(delay/1000)
            return await super().execute(request, now)

    dialogue = TravelDialogue("benchmark", registry, Dispatcher(DelayedMock(registry)))
    agent = VoiceAgent(registry, None)
    generation = 1
    if category == "repair":
        await dialogue.consume(SimpleNamespace(session_id="benchmark", turn_id=1, generation_id=1,
                                               transcript=FLIGHT, repairs=()), lambda: True, reference=NOW)
        calls.clear()
        generation = 2
    draft = SearchDraft(dialogue, generation, partial, NOW, lambda: owns,
                        lambda name, **fields: events.append({"event": name, **fields})) if speculate else None
    # Fixed partial-to-final lead, modeled independently from transport and provider timing.
    await asyncio.sleep(.3)
    if category == "interrupt":
        owns = False
        if draft:
            draft.discard("interrupted")
            await asyncio.gather(draft.task, return_exceptions=True)
        return dict(id=index, category=category, events=events, calls=calls, completed_turn=False)
    start = monotonic()
    turn = SimpleNamespace(session_id="benchmark", turn_id=generation, generation_id=generation,
                           transcript=final, repairs=())
    result = await dialogue.consume(turn, lambda: owns, reference=NOW, draft=draft)
    resolved = monotonic()
    if draft and draft.outcome is None:
        draft.discard("unused_at_commit")
        await asyncio.gather(draft.task, return_exceptions=True)
    reply = await agent.prepare(result, lambda: owns, agent.remember(result), lambda *a, **kw: None)
    return dict(id=index, category=category, calls=calls, events=events, completed_turn=True,
                tool_ms=result.latency_ms["tool"] if result.tool_arguments else None,
                commit_to_result_ms=(resolved-start)*1000,
                render_ms=(monotonic()-resolved)*1000, speech=reply.speech,
                arguments=result.tool_arguments.model_dump(mode="json") if result.tool_arguments else None)


async def run():
    registry = Registry()
    combinations = {}
    cpu, wall = process_time(), monotonic()
    for delay in (0, 200, 400, 800):
        pairs = []
        for i in range(0, len(CASES), 4):
            pairs.extend(await asyncio.gather(*(
                paired_case(index, CASES[index], delay, registry, enabled)
                for index in range(i, min(len(CASES), i+4)) for enabled in (False, True))))
        baseline, optimized = pairs[::2], pairs[1::2]
        comparable = [(old, new) for old, new in zip(baseline, optimized, strict=True) if old["completed_turn"]]
        matched = [new["speech"] == old["speech"] and new["arguments"] == old["arguments"] for old, new in comparable]
        outcomes = Counter(event["outcome"] for row in optimized for event in row["events"] if "outcome" in event)
        issued = sum(event["event"] == "travel_speculation_issued" for row in optimized for event in row["events"])
        combinations[delay] = dict(cases=len(baseline), identical_committed_results=sum(matched),
                                   completed=len(comparable), issued=issued, outcomes=outcomes,
                                   wasted_issued=issued-outcomes["hit"],
                                   hit_savings_ms=percentiles([
                                       old["commit_to_result_ms"]-new["commit_to_result_ms"]
                                       for old, new in comparable
                                       if any(e.get("outcome") == "hit" for e in new["events"])]),
                                   baseline_ms=percentiles([old["commit_to_result_ms"] for old, _ in comparable]),
                                   optimized_ms=percentiles([new["commit_to_result_ms"] for _, new in comparable]),
                                   deterministic_render_ms=percentiles([old["render_ms"] for old, _ in comparable]),
                                   before=baseline, after=optimized)
    return dict(scope="Local synthetic turn input. Tool sleep is simulated, not Ixigo.",
                partial_lead_ms=300, synthetic_post_vad_ms=500,
                endpointing={ms: turns_at(ms) for ms in (1000, 800)}, tools=combinations,
                process_cpu_seconds=process_time()-cpu, wall_seconds=monotonic()-wall,
                peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1024 if sys.platform == "linux" else 1),
                grounding=await score())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase7-local.json"))
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(run()), indent=2, ensure_ascii=False)+"\n")
