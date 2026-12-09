"""Reproduce the synthetic travel ASR pilot and cache successful provider calls locally."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import resource
import subprocess
import tempfile
import time
import wave
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np
import soxr
from dotenv import dotenv_values

from evaluation.asr_smoke import run
from perception.normalize import normalize
from perception.sarvam import SarvamProvider
from perception.travel import TERMS, keyterms
from perception.vad import Vad, load_model
from transport.config import ROOT
from transport.pipeline import AudioPipeline, AudioSettings, PcmChunk
from transport.preprocessing import NoiseMode, RNNoiseLibrary

MANIFEST = Path(__file__).with_name("perception") / "travel.json"
PROFILES = ("clean", "noisy", "biased-noisy", "rnnoise-noisy", "quiet")
NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,:/-]\d+)*(?!\w)")
LEADING_SAMPLES = 5120
SEED = 319


def edits(reference, prediction):
    previous = list(range(len(prediction) + 1))
    for i, a in enumerate(reference, 1):
        row = [i]
        for j, b in enumerate(prediction, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (a != b)))
        previous = row
    return previous[-1]


def detect_terms(text):
    found = set()
    for item in TERMS:
        labels = (item.name, *item.aliases, *((item.code,) if item.code else ()))
        for label in labels:
            alias = normalize(label)
            if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text):
                found.add(item.id)
                break
    return found


def score(case, raw):
    reference, prediction = normalize(case["reference"]), normalize(raw)
    expected = set(case["entities"])
    observed = detect_terms(prediction)
    # A qualified airport or station mention can contain its city name.
    # Restrict false-positive diagnostics to station and airport IDs.
    critical = {x for x in observed if not x.startswith("city:")}
    target_numbers = Counter(NUMBERS.findall(reference))
    observed_numbers = Counter(NUMBERS.findall(prediction))
    return {
        "word_errors": edits(reference.split(), prediction.split()), "words": len(reference.split()),
        "char_errors": edits(reference.replace(" ", ""), prediction.replace(" ", "")),
        "chars": len(reference.replace(" ", "")),
        "entity_errors": len(expected - observed), "entities": len(expected),
        "unexpected_critical_entities": sorted(critical - expected),
        "numeric_correct": sum((target_numbers & observed_numbers).values()),
        "numeric_expected": sum(target_numbers.values()),
        "numeric_exact_utterance": target_numbers == observed_numbers,
    }


def render(cases, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for case in cases:
        path = destination / (case["id"] + ".wav")
        if path.exists():
            continue
        voice = "en-in" if case["language"] == "en" else "hi"
        with tempfile.TemporaryDirectory() as scratch:
            wav = Path(scratch) / "source.wav"
            subprocess.run(["espeak-ng", "-v", voice, "-s", "151", "-w", str(wav), "--", case["reference"]],
                           check=True, stdout=subprocess.DEVNULL)
            path.write_bytes(wav.read_bytes())


def prepare(case, source, profile, library):
    with wave.open(str(source / (case["id"] + ".wav"))) as f:
        if (f.getnchannels(), f.getsampwidth()) != (1, 2):
            raise ValueError("Expected mono WAV PCM16")
        rate = f.getframerate()
        speech = np.frombuffer(f.readframes(f.getnframes()), "<i2")
    audio = soxr.resample(speech, rate, 48000)
    if profile == "quiet":
        audio = np.rint(audio.astype(np.float64) * 10**(-24 / 20)).astype(np.int16)
    elif profile != "clean":
        seed = SEED + int(case["id"].split("-")[1])
        noise = np.random.default_rng(seed).standard_normal(len(audio))
        rms = np.linalg.norm(audio.astype(np.float64)) / np.linalg.norm(noise)
        audio = np.clip(np.rint(audio + noise * rms * 10**(-10 / 20)), -32768, 32767).astype(np.int16)
    audio = np.pad(audio, (3 * LEADING_SAMPLES, 3 * 19200))
    audio = np.pad(audio, (0, (-len(audio)) % 480))
    mode = NoiseMode.RNNOISE if profile == "rnnoise-noisy" else NoiseMode.OFF
    pipeline = AudioPipeline(AudioSettings(noise_mode=mode), library)
    chunks = [chunk.samples for i, frame in enumerate(audio.reshape(-1, 480))
              if (chunk := pipeline.process(frame, i * 10_000_000)[0]) is not None]
    tail, _ = pipeline.finish()
    if tail:
        chunks.append(tail.samples)
    return np.concatenate(chunks)


def local_onset(model, pcm):
    vad = Vad(model)
    for offset in range(0, len(pcm), 512):
        for window in vad.push(PcmChunk(pcm[offset:offset + 512], 16000, offset, 0)):
            if window.speech:
                return (window.end_sample - LEADING_SAMPLES) / 16
    return None


async def experiment(options, cases):
    key = os.environ.get("SARVAM_API_KEY") or dotenv_values(ROOT / ".env").get("SARVAM_API_KEY")
    if not key:
        raise SystemExit("SARVAM_API_KEY is missing")
    model = load_model()
    library = RNNoiseLibrary() if "rnnoise-noisy" in options.profiles else None
    options.cache.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(options.concurrency)

    def prepare_with_onset(case, profile):
        start = time.perf_counter()
        pcm = prepare(case, options.audio, profile, library)
        onset = local_onset(model, pcm)
        return pcm, onset, (time.perf_counter() - start) / (len(pcm) / 16000)

    async def one(case, profile):
        pcm, onset, rtf = await asyncio.to_thread(prepare_with_onset, case, profile)
        provider = SarvamProvider(key, keyterms=keyterms() if profile == "biased-noisy" else ())
        fingerprint = hashlib.sha256(pcm.tobytes() + json.dumps(provider.query, sort_keys=True).encode()).hexdigest()
        cache = options.cache / (fingerprint + ".json")
        cached = cache.exists()
        if cached:
            data = json.loads(cache.read_text())
        else:
            events, metrics = await run(pcm, provider)
            data = {"events": [asdict(e) for e in events], "metrics": metrics}
            if any(e.kind == "final" for e in events) and not any(e.kind == "error" for e in events):
                cache.write_text(json.dumps(data, ensure_ascii=False))
        events, metrics = data["events"], data["metrics"]
        raw = " ".join(e["raw"] for e in events if e["kind"] == "final")
        row = score(case, raw)
        row.update({
            "id": case["id"], "language": case["language"], "profile": profile, "cached": cached,
            "raw": raw, "has_final": bool(raw), "local_processing_rtf": rtf,
            "vad_from_inserted_speech_boundary_ms": onset,
            "provider_errors": [e["raw"] for e in events if e["kind"] == "error"],
            "first_partial_ms": next((m["first_partial_since_input_ms"] for m in metrics
                                      if "first_partial_since_input_ms" in m), None),
            "provider_end_to_final_ms": [m["since_provider_speech_end_ms"] for m in metrics
                                         if "since_provider_speech_end_ms" in m],
            "billed_seconds": sum(m.get("billed_audio_seconds") or 0 for m in metrics
                                  if m["event"] == "asr_session_end"),
        })
        return row

    async def bounded(case, profile):
        async with semaphore:
            return await one(case, profile)

    return await asyncio.gather(*(bounded(case, profile) for profile in options.profiles for case in cases))


def summarize(rows):
    summary = {}
    for profile in dict.fromkeys(row["profile"] for row in rows):
        subset = [row for row in rows if row["profile"] == profile]
        def ratio(top, bottom):
            denominator = sum(row[bottom] for row in subset)
            return sum(row[top] for row in subset) / denominator if denominator else None

        def median(values):
            return float(np.median(values)) if values else None

        summary[profile] = {
            "cases": len(subset),
            "language_counts": dict(Counter(row["language"] for row in subset)),
            "finals": sum(row["has_final"] for row in subset),
            "errors": sum(len(row["provider_errors"]) for row in subset),
            "wer": ratio("word_errors", "words"), "cer": ratio("char_errors", "chars"),
            "critical_entity_miss_rate": ratio("entity_errors", "entities"),
            "written_numeric_accuracy": ratio("numeric_correct", "numeric_expected"),
            "unexpected_critical_entity_count": sum(len(row["unexpected_critical_entities"]) for row in subset),
            "first_partial_median_ms": median([r["first_partial_ms"] for r in subset if r["first_partial_ms"] is not None]),
            "provider_end_to_final_median_ms": median([v for r in subset for v in r["provider_end_to_final_ms"]]),
            "vad_misses_at_point5": sum(r["vad_from_inserted_speech_boundary_ms"] is None for r in subset),
            "vad_from_fixture_boundary_median_ms": median([r["vad_from_inserted_speech_boundary_ms"] for r in subset
                                                           if r["vad_from_inserted_speech_boundary_ms"] is not None]),
            "local_processing_rtf_median": median([r["local_processing_rtf"] for r in subset]),
            "billed_seconds": sum(row["billed_seconds"] for row in subset if not row["cached"]),
        }
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", type=Path, default=ROOT / "metrics/speech-fixtures")
    parser.add_argument("--cache", type=Path, default=ROOT / "metrics/asr-cache")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--limit", type=int, default=9)
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--profiles", nargs="+", choices=PROFILES, default=list(PROFILES[:-1]))
    parser.add_argument("--output", type=Path, default=ROOT / "metrics/speech-benchmark.json")
    options = parser.parse_args()
    cases = json.loads(MANIFEST.read_text())
    if not 1 <= options.limit <= len(cases):
        parser.error(f"--limit must be between 1 and {len(cases)}")
    render(cases, options.audio)
    if options.generate_only:
        print(f"Prepared {len(cases)} synthetic fixtures.")
        return
    start, cpu = time.perf_counter(), time.process_time()
    rows = asyncio.run(experiment(options, cases[:options.limit]))
    result = {
        "model": "saaras:v4", "mode": "codemix", "provenance": "synthetic_espeak_ng",
        "script_policy": "NFKC, preserve script, fold case, normalize digits",
        "noise_seed": SEED, "noisy_snr_db_before_quantization": 10,
        "process_cpu_percent": (time.process_time() - cpu) * 100 / (time.perf_counter() - start),
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "summary": summarize(rows), "records": rows,
    }
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
