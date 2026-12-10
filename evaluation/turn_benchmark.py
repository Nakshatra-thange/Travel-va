"""Matched Phase 4 endpointing traces and recorded/digital interruption controls."""

import argparse
from collections import Counter
import io
import json
from pathlib import Path
import random
import resource
import sys
from time import perf_counter_ns, process_time
from types import SimpleNamespace
import wave

import numpy as np
import soxr

from evaluation.benchmark import fixtures
from perception.asr import Transcript
from perception.turns import FIXED_MS, State, TurnManager, TurnSettings
from perception.vad import RATE, WINDOW, Vad, load_model
from transport.pipeline import PcmChunk

SEED = 40028
POLICIES = [TurnSettings("fixed", ms) for ms in FIXED_MS] + [TurnSettings()]

# Pauses are independent of provider boundaries. A missing suffix denotes an
# open-ended case if pause > 0, or a complete short/ordinary turn otherwise.
SCENARIOS = (
    ("complete", "Please book an evening flight", 0, None),
    ("complete", "Mujhe ek train chahiye", 0, None),
    ("complete", "Get a window seat for my mother", 0, None),
    ("complete", "मुझे कल सुबह पुणे जाना है", 0, None),
    ("complete", "Check the fares for next Sunday", 0, None),
    ("complete", "Show me an airport shuttle tonight", 0, None),
    ("short", "Yes please", 0, None),
    ("short", "हाँ", 0, None),
    ("short", "No thanks", 0, None),
    ("short", "Okay", 0, None),
    ("mid_pause", "I want to book a flight to", 576, "Delhi tomorrow"),
    ("mid_pause", "Mujhe kal Pune se", 672, "Delhi jaana hai"),
    ("mid_pause", "Could you reserve a lower berth for", 512, "my father"),
    ("mid_pause", "अगर सीट मिल जाए तो", 704, "कल जाना है"),
    ("mid_pause", "I'd like to travel tomorrow", 544, "but only after five"),
    ("mid_pause", "Next Friday would work", 384, "if there's an evening flight"),
    ("filler", "Umm actually", 768, "make that Tuesday"),
    ("filler", "हाँ मतलब", 896, "मुंबई जाना है"),
    ("hesitation", "Tickets for", 1024, "next Wednesday"),
    ("hesitation", "I'm thinking", 1216, "of an airport transfer"),
    ("repair", "Mumbai se Delhi", 384, "nahi Pune se Delhi"),
    ("repair", "Tomorrow morning", 480, "actually evening"),
    ("repair", "Two passengers", 416, "sorry three passengers"),
    ("repair", "Do tickets nahi", 384, "teen tickets"),
    ("open", "I want a seat near the", 960, None),
    ("open", "मुझे पुणे से", 960, None),
    ("open", "Uh umm", 960, None),
    ("open", "And then", 1408, None),
)


def frame(manager, probability, start=None):
    offset = manager.sample if start is None else start
    manager.observe("mic", SimpleNamespace(start_sample=offset, end_sample=offset + WINDOW, value=probability))


def synthetic_cases(settings):
    rows = []
    for index, (category, first, pause, second) in enumerate(SCENARIOS):
        turns = []
        manager = TurnManager(f"trace-{index:02}", settings, lambda *a, **kw: None, turns.append)
        manager.attach("mic")

        def segment(text, token):
            frames = 5 if category == "short" else max(8, len(text.split()) * 4)
            for i in range(frames):
                frame(manager, .92)
                if i == frames // 2:
                    manager.accept("mic", Transcript("partial", " ".join(text.split()[:-1]) or text))
            end = manager.sample
            for i in range(5):
                frame(manager, .04)
                if i == 3:
                    manager.accept("mic", Transcript("final", text, end_sample=end, event_id=token))
            return end

        first_end = segment(first, "first")
        if pause:
            for _ in range(max(0, pause // 32 - 5)):
                frame(manager, .05)
        resume = manager.sample
        speech_end = segment(second, "second") if second else first_end
        hold_only = category == "open"
        if not hold_only:
            for _ in range(64):
                frame(manager, .03)
        rows.append(score_case(manager.session_id, category, turns,
                               [(first_end, resume)] if pause else [],
                               None if hold_only else speech_end))
    return rows


def score_case(id, category, turns, hold_spans, speech_end):
    ends = [turn.decision_sample for turn in turns]
    hold = [any(start <= event <= end for event in ends) for start, end in hold_spans]
    detected = next((sample for sample in ends if speech_end is not None and sample >= speech_end), None)
    return dict(id=id, category=category, hold_spans=len(hold), hold_false_cutoffs=sum(hold),
                expected_eot=speech_end is not None, detected_eot=detected is not None,
                extra_commits=max(0, len(ends) - int(detected is not None)),
                delay_ms=(detected - speech_end) / 16 if detected is not None else None,
                decisions=ends, repairs=[repair.marker for turn in turns for repair in turn.repairs])


def summary(rows):
    hold = sum(row["hold_spans"] for row in rows)
    cut = sum(row["hold_false_cutoffs"] for row in rows)
    true = sum(row["detected_eot"] for row in rows)
    missed = sum(row["expected_eot"] and not row["detected_eot"] for row in rows)
    false = sum(row["extra_commits"] for row in rows)
    return dict(cases=len(rows), holds=hold, hold_false_cutoffs=cut, hold_false_cutoff_rate=cut/hold if hold else None,
                eot_tp=true, eot_fp=false, eot_fn=missed, eot_precision=true/(true+false) if true+false else None,
                eot_recall=true/(true+missed) if true+missed else None,
                eot_f1=2*true/(2*true+false+missed) if true+false+missed else None,
                missed_turn_rate=missed/(true+missed) if true+missed else None,
                endpoint_ms=percentiles([row["delay_ms"] for row in rows if row["delay_ms"] is not None]))


def percentiles(values):
    return dict(zip(("p50", "p95", "p99"), np.percentile(values, [50, 95, 99]).tolist())) if len(values) else None


def vad_windows(pcm, model, elapsed):
    vad = Vad(model)
    windows = []
    for i in range(0, len(pcm), WINDOW):
        windows.extend(vad.push(PcmChunk(pcm[i:i+WINDOW], RATE, i, 0)))
    elapsed.extend(window.inference_ms for window in windows)
    return windows


def barge_cases(model, elapsed):
    from evaluation.asr_experiments import synth_noise

    rng = np.random.default_rng(SEED)
    speech = soxr.resample(fixtures()["clean"], 48000, RATE).astype(float)
    # Public LibriSpeech audio is replayed digitally as foreground or competing speech.
    speech = speech[:3*RATE]
    peak = np.max(np.abs(speech))
    tone = np.sin(np.arange(len(speech)) * 2 * np.pi * 440 / RATE)
    specs = (("foreground", True, (.9, .55, .35, .16)),
             ("background_speech", False, (.14, .075, .045)),
             ("echo_tone_only", False, (.15, .07, .03)),
             ("fan_noise", False, (.14, .06)))
    rows = []
    for category, positive, scales in specs:
        for scale in scales:
            cancelled = []
            events = []
            manager = TurnManager("replay", TurnSettings(), lambda name, **event: events.append(name),
                                  on_interrupt=lambda _: cancelled.append(perf_counter_ns()))
            manager.attach("mic")
            for _ in range(12):
                frame(manager, .9)
            manager.accept("mic", Transcript("final", "Yes please", end_sample=manager.sample))
            for _ in range(20):
                frame(manager, .0)
            assert manager.start_playback(manager.generation)
            origin = manager.sample
            signal = (speech/peak if category in ("foreground", "background_speech") else
                      tone if category == "echo_tone_only" else
                      synth_noise("fan", len(speech), rng, RATE))
            pcm = np.pad(np.clip(signal * scale * 32767, -32768, 32767).astype(np.int16), (1600, 3200))
            control_ms = None
            for window in vad_windows(pcm, model, elapsed):
                before = perf_counter_ns()
                frame(manager, window.value, origin + window.start_sample)
                if cancelled and control_ms is None:
                    control_ms = (cancelled[0] - before) / 1e6
            interruption = manager.interruption
            rows.append(dict(category=category, expected=positive, detected=bool(interruption),
                             scale=scale, candidate_count=events.count("turn_interruption_candidate"),
                             confirmation_ms=interruption.confirmation_ms if interruption else None,
                             callback_dispatch_ms=control_ms))
    return rows


def evaluate_human(path, model, elapsed, smart=None, smart_timings=None):
    import pyarrow.parquet as pq
    from perception.smart_turn import CONTEXT, MIN_SILENCE, RECHECK

    source = pq.ParquetFile(path)
    metadata = source.read(columns=["id", "duration", "silence_spans"]).to_pylist()
    eligible = [i for i, row in enumerate(metadata) if 2 <= row["duration"] <= 20
                and any(span["end"] - span["start"] >= .20 for span in row["silence_spans"][:-1])]
    selected = set(random.Random(SEED).sample(eligible, min(12, len(eligible))))
    all_results = {}
    settings = POLICIES + ([TurnSettings("smart-turn")] if smart else [])
    for setting in settings:
        key = setting.mode if setting.mode != "fixed" else f"fixed-{setting.fixed_ms}"
        all_results[key] = []
    offset = 0
    for batch in source.iter_batches(batch_size=4, columns=["id", "audio", "silence_spans", "words"]):
        for index, row in enumerate(batch.to_pylist(), offset):
            if index not in selected:
                continue
            with wave.open(io.BytesIO(row["audio"]["bytes"])) as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
                    raise ValueError("Unexpected benchmark audio format")
                pcm = np.frombuffer(wav.readframes(wav.getnframes()), "<i2")
            pcm = np.pad(pcm, (0, 2 * RATE))
            windows = vad_windows(pcm, model, elapsed)
            spans = [(round(span["start"] * RATE), round(span["end"] * RATE)) for span in row["silence_spans"]]
            transcript_events = []
            previous_word = 0
            for caption_index, (start, _) in enumerate(spans):
                tolerance = 1600 if caption_index < len(spans) - 1 else 6400
                next_word = previous_word
                while next_word < len(row["words"]) and row["words"][next_word]["end"] * RATE <= start + tolerance:
                    next_word += 1
                words = row["words"][previous_word:next_word]
                if not words:
                    continue
                text = " ".join(word["word"].strip() for word in words)
                transcript_events.append((start + 2560, Transcript(
                    "final", text, end_sample=start, event_id=f"caption-{caption_index}",
                )))
                previous_word = next_word
            for setting in settings:
                committed = []
                manager = TurnManager(row["id"], setting, lambda *args, **kw: None, committed.append)
                manager.attach("mic")
                event_index = 0
                anchor = None
                last_inference = 0
                for window in windows:
                    manager.observe("mic", window)
                    while event_index < len(transcript_events) and transcript_events[event_index][0] <= manager.sample:
                        manager.accept("mic", transcript_events[event_index][1])
                        event_index += 1
                    if setting.mode != "smart-turn" or manager.state != State.POSSIBLE_END:
                        continue
                    current = (manager.generation, manager.end)
                    if manager.sample - manager.end < MIN_SILENCE or (
                        current == anchor and manager.sample - last_inference < RECHECK
                    ):
                        continue
                    started = perf_counter_ns()
                    audio_start = max(manager.start, manager.sample - CONTEXT)
                    probability = smart.predict(pcm[audio_start:manager.sample])
                    smart_timings.append((perf_counter_ns() - started)/1e6)
                    manager.set_prediction("mic", current, probability)
                    anchor, last_inference = current, manager.sample
                key = setting.mode if setting.mode != "fixed" else f"fixed-{setting.fixed_ms}"
                hold_spans = [span for span in spans[:-1] if span[1] - span[0] >= .20 * RATE]
                all_results[key].append(score_case(row["id"], "human_hi", committed, hold_spans, spans[-1][0]))
        offset += batch.num_rows
    return {name: dict(summary=summary(rows), cases=rows) for name, rows in all_results.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase4-turns.json"))
    parser.add_argument("--human-parquet", type=Path)
    parser.add_argument("--smart-turn-model", type=Path)
    args = parser.parse_args()
    wall = perf_counter_ns()
    cpu = process_time()
    model = load_model()
    inference = []
    smart_inference = []
    smart = None
    if args.smart_turn_model:
        from perception.smart_turn import SmartTurnModel
        smart = SmartTurnModel(args.smart_turn_model)
    synthetic = {}
    for setting in POLICIES:
        rows = synthetic_cases(setting)
        key = setting.mode if setting.mode != "fixed" else f"fixed-{setting.fixed_ms}"
        synthetic[key] = dict(summary=summary(rows), cases=rows)
    human = evaluate_human(args.human_parquet, model, inference, smart, smart_inference) if args.human_parquet else None
    bars = barge_cases(model, inference)
    negatives = [row for row in bars if not row["expected"]]
    positives = [row for row in bars if row["expected"]]
    report = dict(seed=SEED, synthetic_event_traces=synthetic, human_replay=human,
                  barge_in=dict(cases=bars, false_interruption_rate=sum(r["detected"] for r in negatives)/len(negatives),
                                missed_interruption_rate=sum(not r["detected"] for r in positives)/len(positives),
                                confirmation_ms=percentiles([r["confirmation_ms"] for r in bars if r["detected"]])),
                  vad_inference_ms=percentiles(inference), vad_windows=len(inference),
                  smart_turn_inference_ms=percentiles(smart_inference), smart_turn_requests=len(smart_inference),
                  process_cpu_seconds=process_time()-cpu, wall_seconds=(perf_counter_ns()-wall)/1e9,
                  peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss *
                  (1 if sys.platform == "darwin" else 1024))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("synthetic_event_traces", "human_replay")}, indent=2))


if __name__ == "__main__":
    main()
