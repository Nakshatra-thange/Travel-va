"""Summarize Phase 7 Cloud traces without mixing browser and server clocks."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from evaluation.turn_benchmark import percentiles
from evaluation.voice_integration import SCENARIOS

RESULTS = Path("evaluation/results")


def summarize(cases, matched=None):
    values = defaultdict(list)
    outcomes = {}
    statuses = Counter()
    reasons = Counter()
    costs = defaultdict(float)

    for name, case in cases.items():
        if matched is not None and name not in matched:
            continue
        rows = case["events"]
        if isinstance(rows, dict):
            # Earlier failed traces only retained counts.
            outcomes[name] = False
            continue
        by_event = defaultdict(list)
        for event in rows:
            by_event[event["event"]].append(event)
        retired = [row["status"] for row in by_event["voice_response_retired"]]
        statuses.update(retired)
        expected = ["interrupted", "complete"] if name == "barge-in" else ["complete"] * len(SCENARIOS[name])
        valid = case["pass_checks"] and retired == expected
        outcomes[name] = valid
        eots = [row for row in by_event["turn_decision"] if row["action"] == "EOT"]
        reasons.update(row["reason"] for row in eots)
        for row in by_event["asr_session_end"]:
            if row.get("billed_audio_seconds") is not None:
                costs["reported_asr_seconds"] += row["billed_audio_seconds"]
                costs["asr_sessions_with_usage"] += 1
        for row in by_event["voice_text_ready"]:
            costs["rendered_tts_characters_estimate"] += row["characters"]
        for row in by_event["voice_llm_complete"]:
            costs["reported_openrouter_usd"] += (row.get("usage") or {}).get("cost") or 0
        if not valid:
            continue
        for row in eots:
            values["vad_sample_end_to_commit"].append(row["delay_ms"])
            finals = [e for e in by_event["asr_transcript"] if e["room_clock_ms"] <= row["room_clock_ms"]]
            if finals:
                values["asr_final_to_commit"].append(row["room_clock_ms"]-finals[-1]["room_clock_ms"])
            packets = [e for e in by_event["asr_audio_send"] if e["end_sample"] >= row["speech_end_sample"]]
            if packets:
                values["speech_packet_submission_to_commit"].append(row["room_clock_ms"]-packets[0]["room_clock_ms"])
        for event, fields in (
            ("asr_audio_send", (("queue_wait_ms", "asr_queue_wait"), ("submission_ms", "asr_socket_submission"))),
            ("voice_text_ready", (("duration_ms", "response_text"),)),
            ("voice_tts_first_audio", (("request_ms", "tts_request_to_pcm"),)),
            ("voice_tts_complete", (("duration_ms", "tts_stream_complete_with_playback"),)),
            ("voice_llm_complete", (("first_token_ms", "llm_first_token"), ("duration_ms", "llm_complete"))),
            ("turn_interrupted", (("confirmation_ms", "barge_confirmation"),)),
            ("turn_playback_cancelled", (("cancellation_ms", "server_queue_clear"),)),
        ):
            for row in by_event[event]:
                for key, field in fields:
                    if row.get(key) is not None:
                        values[field].append(row[key])
        for row in by_event["voice_response_started"]:
            for measure, duration in row.get("travel_latency_ms", {}).items():
                if duration is not None:
                    values[measure].append(duration)
        for row in by_event["voice_track_published"]:
            first, = [e for e in by_event["voice_tts_first_audio"] if e["generation_id"] == row["generation_id"]]
            values["first_tts_pcm_to_published_track"].append(row["room_clock_ms"]-first["room_clock_ms"])
        for decoded, start, fixture_end in zip(case["browser_pcm"], case["injected"], case["fixture_speech_end_ms"]):
            if decoded["first_ms"] is not None:
                values["fixture_end_to_decoded"].append(decoded["first_ms"]-start["started"]-fixture_end)
    return dict(passed=sum(outcomes.values()), scenarios=outcomes, response_status=statuses, eot_reasons=reasons,
                latency_ms={name: dict(n=len(samples), **percentiles(samples)) for name, samples in values.items()},
                costs=dict(costs) | {
                    "estimated_sarvam_asr_inr": costs["reported_asr_seconds"]*.49/60 if "reported_asr_seconds" in costs else None,
                    "estimated_sarvam_tts_inr": (costs["rendered_tts_characters_estimate"]*.002
                                                 if "rendered_tts_characters_estimate" in costs else None),
                })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=RESULTS/"phase7-cloud-summary.json")
    args = parser.parse_args()
    suites = {arm: json.loads((RESULTS/f"phase7-cloud-{arm}.json").read_text())
              for arm in ("baseline", "experimental", "reliability", "preconnect")}
    results = {arm: summarize(cases) for arm, cases in suites.items()}
    matched = set.intersection(*(set(case for case, passed in arm["scenarios"].items() if passed)
                                 for arm in results.values()))
    baseline_pairs = {}
    for arm in ("experimental", "reliability", "preconnect"):
        shared = {case for case, passed in results[arm]["scenarios"].items()
                  if passed and results["baseline"]["scenarios"].get(case)}
        baseline_pairs[arm] = dict(cases=sorted(shared), before=summarize(suites["baseline"], shared),
                                   after=summarize(suites[arm], shared))
    args.output.write_text(json.dumps(dict(arms=results, baseline_pairs=baseline_pairs, matched_names=sorted(matched),
                                           matched={arm: summarize(cases, matched) for arm, cases in suites.items()}),
                                      indent=2)+"\n")
