"""Frozen text grounding, failure injection, and optional live provider probes."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from time import monotonic

import numpy as np
from dotenv import dotenv_values

from transport.config import ROOT
from travel_intelligence.dialogue import Clarification, DialogueState, StructuredResult
from travel_intelligence.parsing import Extraction, Intent, IST, Slots
from travel_intelligence.registry import Registry
from travel_intelligence.tools import CancellationPolicy, Offer, PNRStatus, RefundQuote, Request, RunningStatus, ToolResult
from voice_agent.orchestrator import VoiceAgent
from voice_agent.providers import OpenRouterPlanner, ProviderError, SarvamSynthesizer
from voice_agent.render import GroundedRenderer, code

FIXTURE = Path(__file__).with_name("voice") / "holdout-v1.json"
NOW = datetime(2027, 2, 4, 11, tzinfo=IST)
DEPARTURE = datetime(2027, 2, 5, 7, 10, tzinfo=IST)


def result(tool="search_flights", paise=425000, error=None, clarification=None, intent=None):
    intent = intent or tool
    args = {"tool": tool}
    slots = Slots()
    offers = []
    detail = None
    if tool == "search_flights":
        args.update(origin="iata:PNQ", destination="iata:DEL", travel_date=DEPARTURE.date(), passengers=3)
        slots = Slots(origin=args["origin"], destination=args["destination"], travel_date=args["travel_date"],
                      passengers=args["passengers"])
        offers = [Offer(id="mock-frozen", service_number="SIM4021", origin=args["origin"], destination=args["destination"],
                        departure=DEPARTURE, arrival=DEPARTURE+timedelta(minutes=130), duration_minutes=130,
                        seats_available=7, passengers=3, fare_paise=paise, travel_class="economy",
                        quoted_at=NOW, expires_at=NOW+timedelta(minutes=10), leg="outbound")]
    elif tool == "get_pnr_status":
        args["pnr"] = "4123459876"
        detail = PNRStatus(status="confirmed", travellers=2, train_number="12951")
    elif tool == "get_train_running_status":
        args["train_number"] = "12952"
        detail = RunningStatus(train_number="12952", delay_minutes=13, last_reported_at=NOW)
    elif tool == "calculate_refund":
        args["pnr"] = "4123459876"
        detail = RefundQuote(paid_paise=437075, fee_paise=12000, refund_paise=425075)
    elif tool == "get_cancellation_policy":
        args["mode"] = "air"
        detail = CancellationPolicy(mode="air", fee_paise=150000, cutoff_hours=2)
    decision = Intent(name=intent, confidence="rule_match")
    request = None if clarification or intent == "general_travel_query" else Request(**args)
    tool_result = (ToolResult(tool=tool, error=error) if error else ToolResult(tool=tool, offers=offers, detail=detail)) if request else None
    return StructuredResult(
        session_id="frozen", turn_id=1, generation_id=1, committed_transcript="What are the baggage rules?",
        reference_time=NOW, intent=decision, effective_intent=intent, extraction=Extraction(
            intent=decision, slots=slots, evidence={}, issues={},
        ), validated_slots=slots, entity_candidates={}, canonical_entities={},
        dialogue_state=DialogueState(session_id="frozen"), tool_arguments=request, tool_result=tool_result,
        error=error, clarification=clarification, latency_ms={},
    )


async def score():
    rows = []
    registry = Registry()
    renderer = GroundedRenderer(registry)
    for case in json.loads(FIXTURE.read_text())["cases"]:
        group = case["group"]
        want_kind = case.get("kind", "grounded")
        lang = case.get("language", "en")
        prompt = result(case.get("tool", "search_flights"), case.get("paise", 425000), case.get("error"))
        actual = None
        passed = True
        if group == "reject":
            field = case["mutation"]
            if field == "refund_mismatch":
                prompt = result("calculate_refund")
                prompt.tool_result.detail.refund_paise += 1
            else:
                offer = prompt.tool_result.offers[0]
                if field == "unrelated_route":
                    offer.destination = "iata:BOM"
                elif field == "wrong_date":
                    offer.departure += timedelta(days=1)
                    offer.arrival += timedelta(days=1)
                elif field == "wrong_passengers":
                    offer.passengers = 2
                elif field == "expired_quote":
                    offer.expires_at = NOW
                elif field == "invented_identifier":
                    offer.service_number = "CONFIRMED LIVE BOOKING"
                elif field == "no_outbound":
                    offer.leg = "return"
        if group == "clarify":
            prompt = result(clarification=Clarification(slot=case["slot"], question="Clarification needed"))
        if group == "fallback":
            class Fake:
                async def plan(self, _):
                    if case["fault"] == "timeout":
                        raise TimeoutError()
                    raise ProviderError("llm_invalid_plan" if case["fault"] == "invalid" else "llm_http_503")

            actor = VoiceAgent(registry, None, Fake())
            prompt = result(intent="general_travel_query")
            events = []
            actual = await actor.prepare(prompt, lambda: True, actor.remember(prompt),
                                         lambda event, **_: events.append(event))
            passed = events.count("voice_llm_fallback") == 1
        elif group == "cancellation":
            entered = asyncio.Event()

            class Pending:
                async def plan(self, _):
                    entered.set()
                    await asyncio.Future()

            actor = VoiceAgent(registry, None, Pending())
            prompt = result(intent="general_travel_query")
            record = actor.remember(prompt)
            if case["id"] == "retired-before-render":
                reply = await actor.prepare(prompt, lambda: False, record, lambda *a, **k: None)
                passed = reply is None and not entered.is_set()
            else:
                task = asyncio.create_task(actor.prepare(prompt, lambda: True, record, lambda *a, **k: None))
                await asyncio.wait_for(entered.wait(), 1)
                task.cancel()
                try:
                    await task
                    passed = False
                except asyncio.CancelledError:
                    passed = record["agent"] is None
            rows.append(dict(id=case["id"], group=group, passed=passed))
            continue
        elif group == "normalization":
            actual_display, actual_speech = code("0123456789", "en", False), code("0123456789", "en", True)
            passed = actual_display == case["display"][0] and actual_speech == case["speech"][0]
            rows.append(dict(id=case["id"], group=group, passed=passed,
                             display=actual_display, speech=actual_speech))
            continue
        else:
            actual = renderer.render(prompt, lang)
        speech = " ".join(actual.speech)
        exact = all(value in actual.display for value in case.get("display", []))
        preserved = all(value in speech for value in case.get("speech", []))
        unsupported = "CONFIRMED LIVE BOOKING" in speech or (
            group == "reject" and actual.kind == "grounded"
        ) or (actual.kind == "grounded" and not any(word in speech.casefold() for word in ("simulated", "सिम्युलेटेड")))
        passed = passed and actual.kind == want_kind and exact and preserved and not unsupported
        rows.append(dict(id=case["id"], group=group, passed=passed, unsupported_claim=unsupported,
                         critical_fact_exact=exact if "display" in case else None,
                         numeric_speech_preserved=preserved if "speech" in case else None, kind=actual.kind,
                         display=actual.display, speech=speech))
    categories = Counter(row["group"] for row in rows)
    summary = {group: dict(cases=count, passed=sum(row["passed"] for row in rows if row["group"] == group))
               for group, count in categories.items()}
    return dict(holdout_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), cases=rows, summary=summary,
                all_passed=all(row["passed"] for row in rows),
                unsupported_claims=sum(row.get("unsupported_claim", False) for row in rows),
                critical_fact_exact=sum(row.get("critical_fact_exact") is True for row in rows),
                numeric_speech_preserved=sum(row.get("numeric_speech_preserved") is True or
                                             row["group"] == "normalization" and row["passed"] for row in rows))


async def live():
    cfg = {**dotenv_values(ROOT/".env"), **os.environ}
    tts = SarvamSynthesizer(cfg["SARVAM_API_KEY"])
    observations = []
    try:
        for lang in ("en", "hi", "hinglish"):
            reply = GroundedRenderer(Registry()).render(result(), lang)
            started = monotonic()
            last = None
            sizes, gaps, blocks = [], [], []
            first = None
            try:
                async with asyncio.timeout(30):
                    for_text = tts.audio(reply.speech, lang)
                    from contextlib import aclosing
                    async with aclosing(for_text) as audio:
                        async for chunk in audio:
                            now = monotonic()
                            if first is None:
                                first = (now-started)*1000
                            if last is not None:
                                gaps.append((now-last)*1000)
                            last = now
                            sizes.append(len(chunk))
                            blocks.append(chunk)
                completion = (monotonic()-started)*1000
                pcm = np.frombuffer(b"".join(blocks), "<i2").astype(float)
                duration = len(pcm)/tts.sample_rate
                observations.append(dict(language=lang, success=bool(sizes and np.sqrt(np.mean(pcm**2))>0),
                                         first_audio_ms=first, completion_ms=completion, audio_seconds=duration,
                                         realtime_factor=completion/(1000*duration), chunk_bytes=sizes,
                                         inter_chunk_ms=gaps, characters=sum(map(len, reply.speech))))
            except (TimeoutError, ProviderError) as error:
                observations.append(dict(language=lang, success=False, error=str(error) if isinstance(error, ProviderError) else "timeout"))
    finally:
        await tts.close()
    plan = None
    if cfg.get("OPENROUTER_API_KEY"):
        try:
            response = await OpenRouterPlanner(cfg["OPENROUTER_API_KEY"]).plan("What travel documents should I check?")
            plan = dict(topic=response.plan.topic, first_token_ms=response.first_token_ms,
                        completion_ms=response.duration_ms, usage=response.usage)
        except (ProviderError, TimeoutError) as error:
            plan = {"error": str(error) if isinstance(error, ProviderError) else "timeout"}
    return dict(tts=observations, llm=plan)


async def main(args):
    artifact = await score()
    if args.live:
        artifact["provider_probes"] = await live()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2)+"\n")
    print({key: value for key,value in artifact.items() if key != "cases"})
    return not artifact["all_passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make optional paid synthetic provider calls")
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase6-grounding.json"))
    raise SystemExit(asyncio.run(main(parser.parse_args())))
