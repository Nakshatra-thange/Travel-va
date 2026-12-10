"""Frozen Phase 8 text evaluation and opt-in synthetic Chrome/Cloud evaluation."""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from dotenv import dotenv_values

from evaluation.turn_benchmark import percentiles
from evaluation.voice_integration import run as run_cloud, timing_events
from perception.asr import AsrError
from perception.sarvam import SarvamProvider
from transport.config import ROOT
from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.registry import Registry
from travel_intelligence.tools import Dispatcher, MockTravel, ToolFailure
from voice_agent.providers import ProviderError, SarvamSynthesizer

HOLDOUT = ROOT / "evaluation/final/holdout-v1.json"


def compare(expected, actual):
    request = actual.get("tool_arguments") or {}
    result = actual.get("tool_result") or {}
    slots = actual.get("validated_slots") or {}
    checks = {}
    if "intent" in expected:
        checks["intent"] = expected["intent"] == actual.get("effective_intent")
    for key, value in expected.get("slots", {}).items():
        checks["slot_" + key] = slots.get(key) == value
    if "tool" in expected:
        checks["tool"] = request.get("tool") == expected["tool"]
        if expected["tool"] and expected["tool"].startswith("search_"):
            checks["inventory"] = bool(result.get("offers")) and result.get("simulated") is True
    if "clarification" in expected:
        checks["clarification"] = (actual.get("clarification") or {}).get("slot") == expected["clarification"]
    if "error" in expected:
        checks["failure_handling"] = (actual.get("error") or result.get("error")) == expected["error"]
    return checks


async def text_case(case, reference, registry):
    active = True
    fault = None
    calls = []

    class Backend(MockTravel):
        async def execute(self, request, now):
            nonlocal active
            calls.append(request.tool)
            if fault == "stale_generation":
                active = False
            elif fault == "timeout":
                await asyncio.sleep(.1)
            elif fault == "malformed_response":
                return {"tool": "search_flights", "offers": [{"fare_paise": -1}]}
            elif fault:
                raise ToolFailure(fault)
            return await super().execute(request, now)

    dialogue = TravelDialogue(case["id"], registry, Dispatcher(Backend(registry), timeout=.03))
    outputs = []
    for i, expected in enumerate(case["turns"], 1):
        fault = expected.get("fault")
        turn = SimpleNamespace(session_id=case["id"], turn_id=i, generation_id=i,
                               transcript=expected["text"], repairs=())
        result = await dialogue.consume(turn, lambda: active, reference=reference)
        actual = result.model_dump(mode="json") if result else {}
        checks = compare(expected, actual)
        if fault == "stale_generation":
            checks = {"stale_result_rejected": result is None and bool(calls)}
        outputs.append(dict(checks=checks, actual=actual, backend_calls=list(calls)))
        calls.clear()
    return dict(id=case["id"], group=case["group"], turns=outputs,
                passed=all(all(out["checks"].values()) for out in outputs))


def assess(case, browser, events, speech_ends, failure):
    results = []
    for i, target in enumerate(case["turns"], 1):
        travel = browser["travel"].get(str(i), {})
        turn_events = [row for row in events if row.get("turn_id") == i]
        retired = next((row.get("status") for row in turn_events if row["event"] == "voice_response_retired"), None)
        response = browser.get("responses", [])
        response = response[i-1] if i <= len(response) else None
        decoded = browser["decoded"][i-1] if i <= len(browser["decoded"]) else {}
        onset = decoded.get("first_ms")
        injected = browser["injections"]
        latency = onset-injected[i-1]["started"]-speech_ends[i-1] if onset is not None and i <= len(injected) else None
        checks = compare(target, travel)
        expected_status = "interrupted" if case.get("interrupt") and i == 1 else "complete"
        checks["response"] = bool(response)
        checks["tts"] = retired == expected_status
        checks["decoded"] = onset is not None
        if expected_status == "interrupted":
            generation = travel.get("generation_id")
            cancels = [row for row in events if row["event"] == "turn_playback_cancelled"
                       and row.get("generation_id") == generation]
            checks["interrupt"] = len(cancels) == 1 and (cancels[0].get("last_voice_submit_relative_ms") or 0) <= 0
        results.append(dict(expected=target, asr_transcript=travel.get("committed_transcript"),
                            predicted_intent=travel.get("effective_intent"), slots=travel.get("validated_slots"),
                            clarification=travel.get("clarification"), tool=travel.get("tool_arguments"),
                            tool_result=travel.get("tool_result"), response=response, tts_status=retired,
                            browser_decoded=onset is not None, latency_ms=latency, checks=checks))
    expected_turns = len(case["turns"])
    actual_turns = sum(row["event"] == "turn_committed" for row in events)
    passed = not failure and actual_turns == expected_turns and all(all(row["checks"].values()) for row in results)
    failed = [name for row in results for name, passed_check in row["checks"].items() if not passed_check]
    if actual_turns != expected_turns:
        failed.append("turn_count")
    return dict(turns=results, passed=bool(passed), failure=failure, failed_checks=failed,
                expected_outcome="clarification" if case["turns"][-1].get("clarification") else "search",
                event_counts=Counter(row["event"] for row in events), events=timing_events(events))


async def provider_probe():
    key = dotenv_values(ROOT / ".env")["SARVAM_API_KEY"]
    result = {}
    try:
        async with asyncio.timeout(12), SarvamProvider(key).connect() as connection:
            await connection.send_audio(bytes(3200))
            await connection.end()
            result["asr"] = "verified" if any([event["kind"] == "end" async for event in connection.events()]) else "no_end"
    except (AsrError, TimeoutError) as error:
        result["asr"] = str(error) if isinstance(error, AsrError) else "timeout"
    if result["asr"] != "verified":
        return result
    synth = SarvamSynthesizer(key)
    try:
        chunks = [chunk async for chunk in synth.audio(("Ready for the travel demo.",), "en")]
        result["tts"] = "verified" if chunks else "no_pcm"
    except (ProviderError, TimeoutError) as error:
        result["tts"] = str(error) if isinstance(error, ProviderError) else "timeout"
    finally:
        await synth.close()
    return result


def summarize_cloud(artifact):
    if not artifact.get("attempted"):
        return
    cases = list(artifact["cases"].values())
    rows = [turn for case in cases for turn in case["turns"]]
    events = [event for case in cases for event in case["events"]]
    successful = [turn for case in cases if case["passed"] for turn in case["turns"]]
    artifact["successful_turns"] = len(successful)
    data = artifact["labeled_checks"]
    critical = [data[key] for key in ("slot_origin", "slot_destination") if key in data]
    artifact["critical_entity_accuracy"] = [sum(item[i] for item in critical) for i in range(2)]
    artifact["numeric_accuracy"] = data.get("slot_passengers")
    artifact["tts_first_pcm_ms"] = percentiles([
        event["request_ms"] for case in cases if case["passed"] for event in case["events"]
        if event["event"] == "voice_tts_first_audio"])
    artifact["end_to_end_outcomes"] = {
        outcome: [sum(case["passed"] for case in cases if case["expected_outcome"] == outcome),
                  sum(case["expected_outcome"] == outcome for case in cases)]
        for outcome in ("search", "clarification")
    }
    checks = []
    for row in rows:
        # Screen the observed response text against its own validated result.
        # This checks disclosure and visible numbers, not every semantic claim.
        if not row["response"]:
            continue
        offers = (row["tool_result"] or {}).get("offers", [])
        offer = offers[0] if offers else None
        if offer:
            fare = f'{offer["fare_paise"]/100:,.2f}'.removesuffix(".00")
            checks.append(any(label in row["response"].casefold() for label in ("simulated", "सिम्युलेटेड"))
                          and offer["service_number"] in row["response"] and fare in row["response"])
        elif row["clarification"]:
            checks.append(not any(marker in row["response"] for marker in ("SIM", " INR ")))
    artifact["grounding_screen"] = {"passed": sum(checks), "checked": len(checks),
                                    "scope": "Visible offer disclosure, service and fare or clarification without fare/service"}
    seconds = [e["billed_audio_seconds"] for e in events
               if e["event"] == "asr_session_end" and e.get("billed_audio_seconds") is not None]
    characters = sum(e.get("characters", 0) for e in events if e["event"] == "voice_text_ready")
    artifact["cost_estimates"] = {"asr_reported_sessions": len(seconds), "asr_seconds": sum(seconds),
                                  "asr_inr": sum(seconds)*.49/60, "tts_rendered_characters": characters,
                                  "tts_inr": characters*.002}


async def evaluate(cloud, probe_only):
    manifest = json.loads(HOLDOUT.read_bytes())
    artifact = {"manifest_sha256": sha256(HOLDOUT.read_bytes()).hexdigest()}
    if cloud or probe_only:
        artifact["providers"] = await provider_probe()
        if probe_only or artifact["providers"] != {"asr": "verified", "tts": "verified"}:
            return artifact
        cases = {case["id"]: case for case in manifest["audio"]}
        scripts = {key: tuple((case.get("voice", "en-in"), t["text"]) for t in case["turns"])
                   for key, case in cases.items()}
        with tempfile.TemporaryDirectory(prefix="voice-a-final-") as tmp:
            rows = await run_cloud(Path(tmp), list(cases), scripts=scripts,
                                   interruptions={key for key, case in cases.items() if case.get("interrupt")},
                                   assess=lambda key, *data: assess(cases[key], *data))
        denominators, correct = Counter(), Counter()
        for case in rows.values():
            for turn in case["turns"]:
                denominators.update(turn["checks"].keys())
                correct.update(key for key, value in turn["checks"].items() if value)
        artifact.update(cases=rows, passed=sum(row["passed"] for row in rows.values()),
                        attempted=len(rows), conditions="Synthetic speech, headless Chrome, LiveKit Cloud",
                        labeled_checks={key: [correct[key], count] for key, count in denominators.items()},
                        success_latency_ms=percentiles([turn["latency_ms"] for row in rows.values() if row["passed"]
                                                       for turn in row["turns"] if turn["latency_ms"] is not None]),
                        failure_audio_latency_ms=percentiles([turn["latency_ms"] for row in rows.values() if not row["passed"]
                                                             for turn in row["turns"] if turn["latency_ms"] is not None]))
        summarize_cloud(artifact)
        return artifact
    registry = Registry()
    reference = datetime.fromisoformat(manifest["reference"])
    rows = [await text_case(case, reference, registry) for case in manifest["text"]]
    artifact.update(cases=rows, groups={group: {"cases": sum(row["group"] == group for row in rows),
                                               "passed": sum(row["group"] == group and row["passed"] for row in rows)}
                                        for group in ("request", "dialogue", "challenge")})
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cloud", action="store_true")
    modes.add_argument("--probe", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(evaluate(args.cloud, args.probe))
    if args.output:
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n")
    print({key: value for key, value in result.items() if key != "cases"})
