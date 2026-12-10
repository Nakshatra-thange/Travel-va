"""Replay frozen contextual conversations against a checkout with mock travel."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace

from travel_intelligence.dialogue import TravelDialogue
from voice_agent.render import GroundedRenderer


def ratio(numerator, denominator):
    return {"passed": numerator, "total": denominator}


async def evaluate(fixture):
    reference = datetime.fromisoformat(fixture["reference"])
    groups = {}
    traces = []
    for case in fixture["cases"]:
        counts = groups.setdefault(case["group"], Counter())
        room = TravelDialogue(case["id"])
        renderer = GroundedRenderer(room.registry)
        trace = {"id": case["id"], "group": case["group"], "turns": []}
        previous = {}
        for index, expected in enumerate(case["turns"], 1):
            turn = SimpleNamespace(session_id=case["id"], turn_id=index, generation_id=index,
                                   transcript=expected["text"], repairs=())
            result = await room.consume(turn, lambda: True, reference)
            slots = result.validated_slots.model_dump(mode="json")
            if slots["budget_paise"] and slots["budget_per_person"] is None:
                slots["budget_per_person"] = False
            compared = getattr(result, "comparison_arguments", {})
            dispatch = sorted(req.tool for req in compared.values()) if compared else (
                [result.tool_arguments.tool] if result.tool_arguments else [])
            clarification = result.clarification
            actual = clarification.slot if clarification else None
            slot_ok = all(slots[key] == value for key, value in expected["slots"].items())
            question = (not expected.get("question") or bool(clarification and
                        expected["question"] in clarification.question.casefold()))
            options = not expected.get("options") or bool(clarification and expected["options"] == clarification.options)
            clarify_ok = actual == expected["clarify"] and question and options
            tool_ok = dispatch == sorted(expected["dispatch"])
            arguments = list(compared.values()) if compared else [result.tool_arguments] if result.tool_arguments else []
            for request in arguments:
                sent = request.model_dump(mode="json")
                for key, want in expected["slots"].items():
                    if key not in sent:
                        continue
                    actual_value = sent[key]
                    if compared and key in {"origin", "destination"} and want in room.registry.entities:
                        observed = room.registry.entities.get(actual_value)
                        tool_ok &= bool(observed and observed.city == room.registry.entities[want].city)
                    elif not compared or key not in {"travel_class", "departure_time"}:
                        if key == "passengers" and want is None:
                            want = 1
                        if key == "budget_per_person" and want is False and sent["budget_paise"]:
                            actual_value = actual_value or False
                        tool_ok &= actual_value == want
            passed = slot_ok and clarify_ok and tool_ok
            counts.update(turns=1, goals=slot_ok, task_turns=passed,
                          no_clarification_expected=expected["clarify"] is None,
                          unnecessary=expected["clarify"] is None and actual is not None,
                          necessary=expected["clarify"] is not None,
                          relevant_clarification=expected["clarify"] is not None and clarify_ok,
                          dispatch_turns=bool(dispatch),
                          missing_dispatch=bool(expected["dispatch"]) and not dispatch,
                          incorrect_dispatch=bool(dispatch) and (not tool_ok or not slot_ok or not clarify_ok))
            for key, value in expected["slots"].items():
                if previous.get(key) is not None and previous[key] == value:
                    counts.update(preservation_total=1, preserved=slots[key] == value)
            previous.update(expected["slots"])
            tag = expected.get("tag")
            if tag in {"reference", "correction"}:
                counts.update({f"{tag}_total": 1, f"{tag}_passed": passed})
            trace["turns"].append({"user": turn.transcript, "reply": renderer.render(result, "en", concise=True).display,
                                   "slots": {key: value for key, value in slots.items() if value is not None},
                                   "clarification": actual, "dispatch": dispatch, "passed": passed,
                                   "checks": {"slots": slot_ok, "clarification": clarify_ok, "dispatch": tool_ok},
                                   "arguments": [request.model_dump(mode="json", exclude_none=True) for request in arguments]})
        success = all(turn["passed"] for turn in trace["turns"])
        counts.update(conversations=1, success=success, successful_turns=len(trace["turns"]) if success else 0)
        traces.append(trace)
    metrics = {}
    for name, row in groups.items():
        metrics[name] = {
            "joint_goal_accuracy": ratio(row["goals"], row["turns"]),
            "slot_preservation_accuracy": ratio(row["preserved"], row["preservation_total"]),
            "context_reference_accuracy": ratio(row["reference_passed"], row["reference_total"]),
            "correction_accuracy": ratio(row["correction_passed"], row["correction_total"]),
            "unnecessary_clarification_rate": ratio(row["unnecessary"], row["no_clarification_expected"]),
            "necessary_clarification_recall": ratio(row["relevant_clarification"], row["necessary"]),
            "complete_conversation_success": ratio(row["success"], row["conversations"]),
            "average_scripted_turns": row["turns"]/row["conversations"],
            "average_turns_for_successful_conversation": row["successful_turns"]/row["success"] if row["success"] else None,
            "missed_dispatch_turns": row["missing_dispatch"],
            "incorrect_dispatch_rate": ratio(row["incorrect_dispatch"], row["dispatch_turns"]),
            "hosted_interpreter_used": False,
        }
    return {"metrics": metrics, "traces": traces}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=Path("evaluation/contextual/cases-v1.json"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(evaluate(json.loads(args.fixture.read_text())))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
