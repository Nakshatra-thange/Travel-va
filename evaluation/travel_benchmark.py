"""Score the frozen Phase 5 text holdout and report development ASR examples separately."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace

from pydantic import ValidationError

from travel_intelligence.dialogue import TravelDialogue
from travel_intelligence.parsing import INTENTS, IST, extract
from travel_intelligence.registry import Registry, normalize
from travel_intelligence.tools import Dispatcher, MockTravel, Request, ToolFailure

HOLDOUT = Path(__file__).with_name("travel") / "holdout-v1.json"


def pct(numerator, denominator):
    return numerator / denominator if denominator else None


def ms(start):
    return (perf_counter_ns()-start)/1e6


def latency(values):
    data = sorted(values)
    return {f"p{int(p*100)}": data[round((len(data)-1)*p)] for p in (.5, .95, .99)} if data else {}


def entity_scores(registry, cases):
    outputs = {}
    for stage in ("exact", "fuzzy", "phonetic", "context"):
        rows = []
        for query, expected, kind, city in cases:
            started = perf_counter_ns()
            result = registry.resolve(query, kind=kind, city=city, stage=stage)
            elapsed = ms(started)
            candidates = [c.id for c in result.candidates]
            rank = candidates.index(expected)+1 if expected in candidates else None
            rows.append(dict(query=query, expected=expected, selected=result.selected,
                             candidates=candidates, reason=result.reason, rank=rank, ms=elapsed,
                             evidence=[candidate.evidence for candidate in result.candidates]))
        positive = [r for r in rows if r["expected"] is not None]
        resolved = [r for r in rows if r["selected"] is not None]
        outputs[stage] = dict(
            cases=rows,
            top1=pct(sum(r["selected"] == r["expected"] for r in positive), len(positive)),
            recall_at_5=pct(sum(r["rank"] is not None for r in positive), len(positive)),
            mrr=pct(sum(1/r["rank"] for r in positive if r["rank"]), len(positive)),
            false_resolution_rate=pct(sum(r["selected"] != r["expected"] for r in resolved), len(rows)),
            wrong_among_resolved=pct(sum(r["selected"] != r["expected"] for r in resolved), len(resolved)),
            coverage=pct(len(resolved), len(rows)), abstention_rate=1-len(resolved)/len(rows),
            negative_false_accepts=sum(r["selected"] is not None and r["expected"] is None for r in rows),
            latency_ms=latency([r["ms"] for r in rows]),
        )
    return outputs


def intent_scores(registry, cases, reference):
    rows = []
    confusion = {name: Counter() for name in INTENTS}
    tp = fp = fn = 0

    def slot_pairs(values):
        return {(key, normalize(value) if key in ("origin", "destination") else value) for key, value in values.items()}

    for query, expected, expected_slots in cases:
        started = perf_counter_ns()
        result = extract(query, registry, reference)
        elapsed = ms(started)
        observed = result.slots.model_dump(mode="json", exclude_none=True)
        confusion[expected][result.intent.name] += 1
        a, b = slot_pairs(expected_slots), slot_pairs(observed)
        tp += len(a & b)
        fp += len(b - a)
        fn += len(a - b)
        rows.append(dict(query=query, expected=expected, predicted=result.intent.name,
                         expected_slots=expected_slots, slots=observed, ms=elapsed))
    f1s = []
    for name in INTENTS:
        true = confusion[name][name]
        missed = sum(confusion[name].values())-true
        false = sum(row[name] for row in confusion.values())-true
        f1s.append(pct(2*true, 2*true+false+missed) or 0)
    unknown = "unsupported_or_unknown"
    unknown_true = confusion[unknown][unknown]
    return dict(cases=rows, accuracy=pct(sum(r["expected"] == r["predicted"] for r in rows), len(rows)),
                macro_f1=sum(f1s)/len(f1s), confusion_matrix=confusion, unknown_recall=pct(
                    unknown_true, sum(confusion[unknown].values())),
                unknown_precision=pct(unknown_true, sum(row[unknown] for row in confusion.values())),
                slots=dict(tp=tp, fp=fp, fn=fn, precision=pct(tp,tp+fp), recall=pct(tp,tp+fn), f1=pct(2*tp,2*tp+fp+fn)),
                latency_ms=latency([r["ms"] for r in rows]))


def number_scores(registry, cases, reference):
    rows = []
    for query, key, expected in cases:
        parsed = extract(query, registry, reference)
        actual = parsed.slots.model_dump(mode="json")[key]
        rows.append(dict(query=query, field=key, expected=expected, actual=actual, issues=parsed.issues))
    return dict(cases=rows, exact=pct(sum(r["expected"] == r["actual"] for r in rows), len(rows)),
                by_field={key: pct(sum(r["actual"] == r["expected"] for r in rows if r["field"] == key),
                                   sum(r["field"] == key for r in rows)) for key in sorted({r["field"] for r in rows})})


def turn(room, number, text):
    return SimpleNamespace(session_id=room, turn_id=number, generation_id=number, transcript=text, repairs=())


async def dialogue_scores(registry, cases, reference):
    rows, latencies = [], []
    for index, case in enumerate(cases):
        room = f"eval-{index+1}"
        dialogue = TravelDialogue(room, registry)
        result = None
        previous = {}
        for number, text in enumerate(case["turns"], 1):
            if result:
                previous = result.validated_slots.model_dump(mode="json")
            result = await dialogue.consume(turn(room, number, text), lambda: True, reference)
            latencies.append(result.latency_ms)
        observed = result.validated_slots.model_dump(mode="json")
        question = result.clarification.slot if result.clarification else None
        tool = result.tool_arguments.tool if result.tool_arguments else None
        expected = case["goal"]
        goal = all(observed[key] == value for key, value in expected.items())
        preserved = sum(observed.get(key) == previous.get(key) for key in case["preserve"])
        args = result.tool_arguments.model_dump(mode="json") if result.tool_arguments else {}
        expected_args = {key: val for key, val in expected.items() if key in Request.model_fields and val is not None}
        rows.append(dict(**case, actual={key: observed[key] for key in expected}, actual_question=question,
                         actual_tool=tool, joint_goal=goal, preserved=preserved, args_match=(
                             tool == case["tool"] and all(args.get(k) == v for k,v in expected_args.items())
                         ) if case["tool"] else None, error=result.error))
    corrections = [r for r in rows if r["preserve"] and r["tool"] in ("search_trains", "search_flights")]
    with_tool = [r for r in rows if r["tool"]]
    needing_clarification = [r for r in rows if r["question"]]
    return dict(
        cases=rows, joint_goal=pct(sum(r["joint_goal"] for r in rows), len(rows)),
        correction=pct(sum(r["joint_goal"] and r["actual_tool"] == r["tool"] for r in corrections), len(corrections)),
        slot_preservation=pct(sum(r["preserved"] for r in rows), sum(len(r["preserve"]) for r in rows)),
        clarification=pct(sum(r["question"] == r["actual_question"] for r in needing_clarification), len(needing_clarification)),
        tool_selection=pct(sum(r["tool"] == r["actual_tool"] for r in rows),len(rows)),
        tool_arguments=pct(sum(r["args_match"] for r in with_tool),len(with_tool)),
        invalid_execution_rate=pct(sum(r["actual_tool"] is not None for r in needing_clarification),len(needing_clarification)),
        latency_ms={key:latency([r[key] for r in latencies if key in r and r[key] > 0])
                    for key in ("extraction","entity_resolution","dialogue","tool")},
    )


class Faults:
    def __init__(self, backend, failure):
        self.backend, self.failure, self.calls = backend, failure, 0

    async def execute(self, request, now):
        self.calls += 1
        if self.failure == "rate_limit_once" and self.calls == 1:
            raise ToolFailure("rate_limit")
        if self.failure == "timeout":
            await asyncio.sleep(.1)
        if self.failure == "malformed_response":
            return {"tool":request.tool, "offers":[{"id":"incomplete"}]}
        return await self.backend.execute(request, now)


async def tool_scores(registry, cases, reference):
    rows = []
    for name, args, fault, expected in cases:
        backend = Faults(MockTravel(registry), fault)
        started = perf_counter_ns()
        attempts = 0
        try:
            request = Request(tool=name, **args)
        except ValidationError:
            actual = "invalid_request"
        else:
            response = await Dispatcher(backend, timeout=.015).run(request, reference, lambda: True)
            actual, attempts = response.error, response.attempts
        rows.append(dict(tool=name, args=args, injected=fault, expected=expected, actual=actual,
                         attempts=attempts, calls=backend.calls, ms=ms(started)))
    request = Request(tool="get_pnr_status", pnr="4321239876")
    allowed = True

    class Delayed:
        async def execute(self, request, now):
            nonlocal allowed
            allowed = False
            return await MockTravel(registry).execute(request, now)

    stale = await Dispatcher(Delayed()).run(request, reference, lambda: allowed)
    return dict(cases=rows, failure_handling=pct(sum(r["expected"] == r["actual"] for r in rows),len(rows)),
                stale_result_rejected=stale.error == "stale_generation" and not stale.detail,
                mock_latency_ms=latency([r["ms"] for r in rows if r["injected"] is None and r["calls"]]))


def development(registry):
    known = (("Kesar Bangalore","rail:SBC"),("Nizamudin","rail:NZM"),("Bombay Central","rail:MMCT"),
             ("Lokmanya Tilak","rail:LTT"),("Bangalore airport","iata:BLR"),
             ("अहमदाबाद Junction","rail:ADI"),("छत्रपति शिवाजी महाराज Terminus","rail:CSMT"),
             ("इंदिरा गांधी अंतर्राष्ट्रीय हवाई अड्डा","iata:DEL"))
    dev_entities = [dict(text=query, expected=correct, actual=registry.resolve(query).selected) for query, correct in known]
    for run_id, mention, expected in (
        ("browser-ready-en-01", "C. H. Hatrapati Shivaji Maharaj Terminus", "rail:CSMT"),
        ("browser-hinglish-01", "Lakmanjya Tilak Terminus", "rail:LTT"),
        ("browser-hi-01", "Hazrat Nizamuddin", "rail:NZM"),
    ):
        source = Path(__file__).with_name("results") / "phase31" / f"{run_id}.json"
        raw = json.loads(source.read_text())["browser"]["raw"]
        assert mention in raw
        dev_entities.append(dict(text=mention, expected=expected, actual=registry.resolve(mention).selected,
                                 source=f"phase31/{run_id}.json"))
    clean = Path(__file__).with_name("results") / "phase32" / "clean.json"
    originals = {row["id"]: row["score"]["raw"] for row in json.loads(clean.read_text())["utterances"]}
    expected = {
        "tts-22": {"travel_date":"2027-07-18","departure_time":"07:00"},
        "tts-24":{"travel_date":"2027-08-16","departure_time":"21:00"},
        "tts-25":{"budget_paise":175000,"passengers":2},
        "tts-29":{"departure_time":"08:00"},
        "tts-31":{"travel_date":"2027-10-12","adults":2},
        "tts-37":{"departure_time":"22:00"},
    }
    dev_numeric=[]
    for id, fields in expected.items():
        parsed = extract(originals[id],registry,datetime(2027,6,1,9,tzinfo=IST))
        values = parsed.slots.model_dump(mode="json")
        dev_numeric.append(dict(id=id, hypothesis=originals[id], expected=fields,
                                actual={key:values[key] for key in fields}, issues=parsed.issues))
    return dict(entity=dev_entities,numeric_examples=dev_numeric)


async def run(path):
    data = json.loads(path.read_text())
    registry = Registry(phonetic=True)
    reference = datetime.fromisoformat(data["reference"])
    return dict(holdout_sha256=sha256(path.read_bytes()).hexdigest(), reference=data["reference"],
                cases=sum(len(data[k]) for k in ("entity","intent_slots","numeric_dates","dialogue","tools")),
                entity=entity_scores(registry,data["entity"]), intent_slots=intent_scores(registry,data["intent_slots"],reference),
                numeric_dates=number_scores(registry,data["numeric_dates"],reference),
                dialogue=await dialogue_scores(registry,data["dialogue"],reference),
                tools=await tool_scores(registry,data["tools"],reference), development_only=development(registry))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", type=Path, default=HOLDOUT)
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase5-travel.json"))
    options = parser.parse_args()
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(asyncio.run(run(options.holdout)), ensure_ascii=False, indent=2)+"\n")
