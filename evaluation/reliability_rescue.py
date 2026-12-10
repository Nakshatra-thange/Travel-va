"""Compare historical committed transcripts and frozen references, or run a new Cloud holdout."""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace

from evaluation.final_evaluation import HOLDOUT, assess, compare, evaluate, provider_probe, summarize_cloud, text_case
from evaluation.turn_benchmark import percentiles
from evaluation.voice_integration import SCENARIOS, run
from transport.config import ROOT
from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.registry import Registry

RESULTS = ROOT / "evaluation/results"
UNSEEN = ROOT / "evaluation/final/rescue-unseen-v1.json"


async def oracle(manifest, archive):
    reference = datetime.fromisoformat(manifest["reference"])
    cases = {}
    for definition in manifest["audio"]:
        case = archive["cases"][definition["id"]]
        commits = {e["turn_id"]: e for e in case["events"] if e["event"] == "turn_committed"}
        decisions = {e["turn_id"]: e for e in case["events"] if e.get("action") == "EOT"}
        observed = {}
        for origin in ("oracle", "committed"):
            dialogue = TravelDialogue(definition["id"])
            records = []
            for i, expected in enumerate(definition["turns"], 1):
                raw = expected["text"] if origin == "oracle" else case["turns"][i-1]["asr_transcript"]
                event, decision = commits.get(i, {}), decisions.get(i, {})
                turn = SimpleNamespace(session_id=definition["id"], turn_id=i, generation_id=i, transcript=raw or "",
                                       repairs=(), used_partial=origin == "committed" and event.get("used_partial", False),
                                       reason=decision.get("reason") if origin == "committed" else None)
                result = await dialogue.consume(turn, lambda: True, reference)
                output = result.model_dump(mode="json") if result else {}
                checks = compare(expected, output)
                request = output.get("tool_arguments")
                wrong = request is not None and (request.get("tool") != expected.get("tool")
                    or any(request.get(k) != v for k, v in expected.get("slots", {}).items()))
                records.append(dict(transcript=raw, checks=checks, incorrect_dispatch=wrong, actual=output))
            observed[origin] = records
        observed["historical_cloud_passed"] = case["passed"]
        observed["audio_frames"] = case["event_counts"].get("frame", 0)
        observed["late_finals"] = case["event_counts"].get("turn_transcript_late", 0)
        observed["partial_commits"] = sum(bool(e.get("used_partial")) for e in commits.values())
        cases[definition["id"]] = observed
    return {"cases": cases, "summary": {
        source: {
            "passed": sum(all(all(row["checks"].values()) for row in case[source]) for case in cases.values()),
            "evaluated": len(cases),
            "incorrect_dispatches": sum(row["incorrect_dispatch"] for case in cases.values() for row in case[source]),
            "clarification_correct": sum(row["checks"].get("clarification", False)
                                         for case in cases.values() for row in case[source]),
        } for source in ("oracle", "committed")}}


def assess_with_evidence(case, browser, events, ends, failure):
    outcome = assess(case, browser, events, ends, failure)
    outcome["browser_recognition"] = browser.get("recognition", [])
    outcome["travel_evidence"] = {
        turn: {key: value.get(key) for key in ("extraction", "entity_candidates", "dialogue_state")}
        for turn, value in browser["travel"].items()
    }
    outcome["incorrect_dispatches"] = sum(
        bool(row["tool"]) and
        (not row["checks"].get("tool") or any(not ok for key, ok in row["checks"].items() if key.startswith("slot_")))
        for row in outcome["turns"])
    return outcome


async def one_case(directory, case):
    key = case["id"]
    script = tuple((case.get("voice", "en-in"), turn["text"]) for turn in case["turns"])
    rows = await run(directory, [key], scripts={key: script},
                     interruptions={key} if case.get("interrupt") else set(),
                     assess=lambda _, *data: assess_with_evidence(case, *data))
    (directory / "case-result.json").write_text(json.dumps(rows[key], ensure_ascii=False))


async def isolated_case(root, case):
    directory = root / case["id"]
    directory.mkdir()
    definition = directory / "definition.json"
    definition.write_text(json.dumps(case, ensure_ascii=False))
    with (directory / "worker.log").open("wb") as log:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "evaluation.reliability_rescue", "worker", "--output", str(definition),
            stdout=log, stderr=log, start_new_session=True)
        failure = None
        try:
            async with asyncio.timeout(125):
                await child.wait()
        except TimeoutError:
            failure = "worker_timeout"
        finally:
            # An SDK panic may bypass the worker's Chrome cleanup.
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                async with asyncio.timeout(3):
                    await child.wait()
            except TimeoutError:
                os.killpg(child.pid, signal.SIGKILL)
                await child.wait()
    result = directory / "case-result.json"
    if result.exists():
        return json.loads(result.read_text())
    log = (directory / "worker.log").read_text(errors="replace")
    if not failure:
        failure = ("livekit_ffi_panic" if "FFI Panic" in log else f"worker_exit_{child.returncode}")
    metric = directory / "metrics.jsonl"
    events = []
    if metric.exists():
        for line in metric.read_text().splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("room") != "_":
                events.append(row)
    return assess_with_evidence(case, {"travel": {}, "decoded": [], "injections": []}, events, [], failure)


async def cloud(definitions):
    status = await provider_probe()
    artifact = {"providers": status}
    if status != {"asr": "verified", "tts": "verified"}:
        return artifact
    rows = {}
    with tempfile.TemporaryDirectory(prefix="voice-a-rescue-") as tmp:
        for case in definitions:
            row = await isolated_case(Path(tmp), case)
            rows[case["id"]] = row
            print(case["id"], "passed" if row["passed"] else row["failure"] or "failed checks", flush=True)
    matches = Counter()
    for case in rows.values():
        for turn in case["turns"]:
            matches.update(k for k, v in turn["checks"].items() if v)
    # Counters count all labeled checks, including failures.
    counts = Counter(k for case in rows.values() for turn in case["turns"] for k in turn["checks"])
    artifact.update(cases=rows, passed=sum(r["passed"] for r in rows.values()), attempted=len(rows),
                    labeled_checks={k: [matches[k], n] for k, n in counts.items()},
                    incorrect_dispatches=sum(row["incorrect_dispatches"] for row in rows.values()))
    for passed, label in ((True, "success_latency_ms"), (False, "failure_audio_latency_ms")):
        artifact[label] = percentiles([t["latency_ms"] for r in rows.values() if r["passed"] == passed
                                       for t in r["turns"] if t["latency_ms"] is not None])
    summarize_cloud(artifact)
    return artifact


FIRST_FAILURES = {
    "flight-evening": "ASR finalization",
    "hindi-delhi": "Slot extraction",
    "hinglish-kolkata": "Slot extraction",
    "train-jaipur": "ASR recognition",
    "missing-date": "ASR finalization",
    "invalid-pnr": "ASR finalization",
    "repair-mumbai": "ASR recognition",
    "interrupt-pune": "ASR finalization",
}


def dashboard_summary(archive):
    def saved(suffix):
        return json.loads((RESULTS / f"phase81-{suffix}.json").read_text())

    cloud = {}
    for kind in ("replay", "unseen", "demo"):
        if not (RESULTS / f"phase81-cloud-{kind}.json").exists():
            continue
        run_result = saved("cloud-" + kind)
        cloud[kind] = {key: value for key, value in run_result.items() if key in (
            "providers", "attempted", "passed", "success_latency_ms", "failure_audio_latency_ms",
            "successful_turns", "incorrect_dispatches", "end_to_end_outcomes", "labeled_checks",
        )}
    new_oracle = saved("unseen-oracle")
    return {
        "historical_cloud": {"passed": archive["passed"], "attempted": archive["attempted"]},
        "historical_first_failures": FIRST_FAILURES,
        "first_failure_counts": Counter(FIRST_FAILURES.values()),
        "before": saved("before")["summary"],
        "after": saved("after")["summary"],
        "historical_text": json.loads((RESULTS / "phase8-text.json").read_text())["groups"],
        "text_replay": saved("text-replay")["groups"],
        "unseen_oracle": {key: new_oracle[key] for key in ("passed", "attempted")},
        "cloud": cloud,
    }


def demo_definitions():
    route = {"origin": "iata:PNQ", "destination": "iata:DEL"}
    demos = []
    for name in ("correction", "missing-origin", "barge-in"):
        turns = []
        for index, (_, transcript) in enumerate(SCENARIOS[name]):
            if name == "missing-origin":
                expected = {"tool": None, "clarification": "origin", "slots": {"destination": "iata:DEL"}}
            else:
                expected = {"tool": "search_flights", "slots": route | ({"passengers": 3} if index else {})}
            turns.append(dict(expected, text=transcript, intent="search_flights"))
        demos.append({"id": name, "turns": turns, "interrupt": name == "barge-in"})
    return demos


async def main(args):
    manifest = json.loads(HOLDOUT.read_text())
    archive = json.loads((RESULTS / "phase8-cloud.json").read_text())
    if args.mode == "worker":
        await one_case(args.output.parent, json.loads(args.output.read_text()))
        return
    if args.mode == "summary":
        result = dashboard_summary(archive)
    elif args.mode == "oracle":
        result = await oracle(manifest, archive)
    elif args.mode == "text":
        result = await evaluate(False, False)
    elif args.mode == "oracle-unseen":
        reference = datetime.fromisoformat(manifest["reference"])
        registry = Registry()
        cases = [await text_case(dict(case, group="unseen"), reference, registry)
                 for case in json.loads(UNSEEN.read_text())]
        result = {"cases": cases, "passed": sum(case["passed"] for case in cases), "attempted": len(cases)}
    elif args.mode == "cloud-demo":
        result = await cloud(demo_definitions())
    else:
        definitions = ([c for c in manifest["audio"] if not archive["cases"][c["id"]]["passed"]] if args.mode == "cloud-replay"
                       else json.loads(UNSEEN.read_text()))
        result = await cloud(definitions)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print({k: v for k, v in result.items() if k != "cases"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("oracle", "oracle-unseen", "text", "cloud-replay", "cloud-unseen", "cloud-demo", "summary", "worker"))
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
