"""Cached paired Phase 3.1 experiments for public/synthetic fixtures only."""

import argparse
import asyncio
import hashlib
import io
import json
import os
import platform
import resource
import statistics
import time
import wave
from pathlib import Path

import numpy as np
import soxr
from aiohttp import ClientSession, ClientTimeout, FormData
from dotenv import dotenv_values

from evaluation.asr_accuracy import AUDIO, RESULTS, average, diagnostics
from evaluation.benchmark import fixtures
from evaluation.perception_benchmark import MANIFEST
from perception.asr import AsrError, AsrStream
from perception.sarvam import SarvamProvider
from perception.travel import BY_ID, keyterms
from transport.config import ROOT
from transport.pipeline import AudioPipeline, AudioSettings, PcmChunk
from transport.preprocessing import NoiseMode, RNNoiseLibrary

OUT = RESULTS / "phase31"
CAMPAIGN = {
    "sarvam_rest": {"route": "rest"},
    "sarvam_direct": {"route": "direct", "minimal": True},
    "sarvam_pipeline": {},
    "direct_same_pcm": {"route": "direct"},
    "auto_native": {"mode": "transcribe"},
    "auto_roman": {"mode": "translit"},
    "oracle_native": {"mode": "transcribe", "oracle_language": True},
    "balanced": {"stream_type": "balanced"},
    "chunk_20": {"packet_ms": 20},
    "chunk_40": {"packet_ms": 40},
    "chunk_80": {"packet_ms": 80},
    "short_tail": {"tail_ms": 320},
    "fan_20": {"noise": "fan", "snr": 20},
    "fan_10": {"noise": "fan", "snr": 10},
    "fan_10_rn": {"noise": "fan", "snr": 10, "rnnoise": True},
    "traffic_5": {"noise": "traffic", "snr": 5},
    "traffic_5_rn": {"noise": "traffic", "snr": 5, "rnnoise": True},
    "crowd_0": {"noise": "crowd", "snr": 0},
    "crowd_0_rn": {"noise": "crowd", "snr": 0, "rnnoise": True},
    "small_fixed": {"noise": "fan", "snr": 10, "keyterms": "small_fixed"},
    "small_keyterms": {"noise": "fan", "snr": 10, "keyterms": "small_oracle"},
    "medium_keyterms": {"noise": "fan", "snr": 10, "keyterms": "medium_fixed"},
    "broad_keyterms": {"noise": "fan", "snr": 10, "keyterms": "broad_fixed"},
    "assembly_agent": {"provider": "assemblyai"},
    "assembly_agent_fan": {"provider": "assemblyai", "noise": "fan", "snr": 10},
}
CASES = ("en-01", "hi-01", "hinglish-01", "en-03", "hi-02", "hinglish-03",
         "en-06", "hi-07", "hinglish-07")
TRIO = CASES[:3]
REFERENCE = {"default": "sarvam_pipeline", "ablation": "minimal necessary resampling, no RNNoise"}
CACHE = ROOT / "metrics/phase31-cache"


def keys():
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    return env.get("SARVAM_API_KEY"), env.get("ASSEMBLYAI_API_KEY") or env.get("ASSEMBLY_API_KEY")


def synth_noise(kind, size, rng, rate):
    if kind == "crowd":
        speech = fixtures()["clean"].astype(np.float64)
        shifted = np.resize(speech, size) + .65 * np.resize(np.roll(speech, 8829), size)
        return shifted / 32768
    white = rng.normal(size=size)
    if kind == "traffic":
        span = max(1, rate // 240)
        envelope = .3 + .7 * np.sin(np.arange(size) / rate * 2.7) ** 2
        return np.convolve(white, np.ones(span) / span, mode="same") * envelope
    return .8 * np.sin(2 * np.pi * np.arange(size) / rate * 137) + .3 * white


def prepare(case, settings):
    started = time.perf_counter()
    with wave.open(str(AUDIO / (case["id"] + ".wav"))) as f:
        assert (f.getnchannels(), f.getsampwidth()) == (1, 2)
        rate = f.getframerate()
        raw = np.frombuffer(f.readframes(f.getnframes()), "<i2")
    source = soxr.resample(raw, rate, 48000)
    mixed = source
    actual_snr = None
    if (noise_type := settings.get("noise")) is not None:
        seed = 319 + int(case["id"].split("-")[1])
        noise = synth_noise(noise_type, source.size, np.random.default_rng(seed), 48000)
        signal = source.astype(np.float64)
        mix = noise * (np.linalg.norm(signal) / np.linalg.norm(noise)) * 10**(-settings["snr"]/20)
        mixed = np.clip(np.rint(signal + mix), -32768, 32767).astype(np.int16)
        actual_snr = 20 * np.log10(np.linalg.norm(signal) / np.linalg.norm(mixed.astype(np.float64) - signal))
    padded = np.pad(mixed, (15360, settings.get("tail_ms", 1200) * 48))
    padded = np.pad(padded, (0, (-padded.size) % 480))
    runtime = []
    if settings.get("minimal"):
        pcm = soxr.resample(raw, rate, 16000)
        n = padded.size // 3
        pcm = np.pad(pcm, (5120, n - pcm.size - 5120))
    else:
        mode = NoiseMode.RNNOISE if settings.get("rnnoise") else NoiseMode.OFF
        pipeline = AudioPipeline(AudioSettings(noise_mode=mode),
                                 RNNoiseLibrary() if mode is NoiseMode.RNNOISE else None)
        output = []
        for i, frame in enumerate(padded.reshape(-1, 480)):
            begin = time.perf_counter_ns()
            chunk, _, _ = pipeline.process(frame, i * 10_000_000)
            runtime.append((time.perf_counter_ns() - begin) / 1e6)
            if chunk:
                output.append(chunk.samples)
        tail, _ = pipeline.finish()
        if tail:
            output.append(tail.samples)
        pcm = np.concatenate(output)
    assert pcm.dtype == np.int16 and pcm.ndim == 1 and pcm.size == padded.size // 3
    signed = pcm.astype(np.float64)
    return pcm, {
        "source_rate": rate, "source_samples": raw.size, "input_48k_samples": padded.size,
        "provider_samples": pcm.size, "duration_s": pcm.size / 16000,
        "audio_sha256": hashlib.sha256(pcm.astype("<i2", copy=False).tobytes()).hexdigest(),
        "rms": float(np.sqrt(np.mean(signed*signed))) / 32768, "peak": float(np.max(np.abs(signed))) / 32768,
        "clipped": int(np.count_nonzero((signed == -32768) | (signed == 32767))),
        "measured_input_snr_db": actual_snr, "tail_ms_added": settings.get("tail_ms", 1200),
        "leading_ms_added": 320, "format": "16 kHz mono PCM16 little-endian",
        "preprocessing_p95_ms": float(np.percentile(runtime, 95)) if runtime else None,
        "offline_rtf": (time.perf_counter()-started)/(pcm.size/16000),
    }


def configure(case, condition, sarvam_key, assembly_key):
    if condition.get("provider") == "assemblyai":
        from perception.assemblyai import AssemblyAIProvider
        return AssemblyAIProvider(assembly_key)
    hint = condition.get("keyterms")
    terms = ()
    if hint == "broad_fixed":
        terms = keyterms()
    elif hint == "medium_fixed":
        terms = ("Chhatrapati Shivaji Maharaj Terminus", "Hazrat Nizamuddin", "KSR Bengaluru",
                 "Lokmanya Tilak Terminus", "Ahmedabad Junction", "Indira Gandhi International Airport")
    elif hint == "small_fixed":
        terms = ("Hazrat Nizamuddin", "Ahmedabad Junction")
    elif hint == "small_oracle":
        terms = tuple(BY_ID[id].name for id in case["entities"] if id in BY_ID)
    lang = {"en": "en-IN", "hi": "hi-IN"}.get(case["language"], "auto") if condition.get("oracle_language") else "auto"
    return SarvamProvider(sarvam_key, language=lang, mode=condition.get("mode", "codemix"), keyterms=terms,
                          stream_type=condition.get("stream_type", "fast"))


async def pace(pcm, send, packet_ms):
    size = packet_ms * 16
    started = time.monotonic()
    for i in range(0, pcm.size, size):
        delay = started + i / 16000 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        await send(i, pcm[i:i+size])
    left = started + pcm.size / 16000 - time.monotonic()
    if left > 0:
        await asyncio.sleep(left)


async def client_stream(pcm, provider, packet_ms):
    events, metrics = [], []
    ready = asyncio.Event()
    def observe(event):
        events.append(event)
        if event.kind == "error" or (event.kind == "status" and event.raw == "provider_ready"):
            ready.set()
    stream = AsrStream(provider, observe, lambda name, **fields: metrics.append({"event": name, **fields}),
                       packet_ms=packet_ms)
    try:
        await asyncio.wait_for(ready.wait(), 18)
        if not stream.failure:
            async def send(i, samples):
                stream.push(PcmChunk(samples, 16000, i, 0))
            await pace(pcm, send, packet_ms)
    finally:
        await stream.close()
    return " ".join(event.raw for event in events if event.kind == "final"), metrics


async def direct_stream(pcm, provider, packet_ms):
    metrics, finals = [], []
    started = time.monotonic()
    async with provider.connect() as socket:
        metrics.append({"event": "asr_connected", "elapsed_ms": (time.monotonic()-started)*1000})
        begin = time.monotonic()
        async def send(i, samples):
            await socket.send_audio(samples.astype("<i2", copy=False).tobytes())
        async def feed():
            await pace(pcm, send, packet_ms)
            await socket.end()
        async def read():
            speech_end = None
            first = True
            seen = set()
            async for event in socket.events():
                kind = event["kind"]
                if kind == "partial" and event["text"].strip() and first:
                    first = False
                    metrics.append({"event": "asr_transcript", "first_partial_since_input_ms": (time.monotonic()-begin)*1000})
                if kind == "speech_end":
                    speech_end = time.monotonic()
                if kind == "final" and event["text"].strip():
                    key = (event.get("start_sample"), event.get("end_sample"), event["text"])
                    if key not in seen:
                        finals.append(event["text"])
                        seen.add(key)
                        if speech_end is not None:
                            metrics.append({"event": "asr_transcript", "since_provider_speech_end_ms": (time.monotonic()-speech_end)*1000})
                            speech_end = None
                if kind == "end":
                    metrics.append({"event": "asr_session_end", "billed_audio_seconds": event.get("audio_seconds")})
        async with asyncio.timeout(pcm.size/16000+15):
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(feed())
                tasks.create_task(read())
    return " ".join(finals), metrics


async def rest(pcm, provider):
    with io.BytesIO() as buf:
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(pcm.astype("<i2", copy=False).tobytes())
        wav_data = buf.getvalue()
    form = FormData()
    form.add_field("file", wav_data, filename="fixture.wav", content_type="audio/wav")
    for k, v in (("model", "saaras:v4"), ("mode", "codemix"), ("language_code", "unknown")):
        form.add_field(k, v)
    async with ClientSession(timeout=ClientTimeout(total=18)) as http:
        start = time.monotonic()
        async with http.post("https://api.sarvam.ai/speech-to-text", data=form,
                             headers={"api-subscription-key": provider.key}) as response:
            if response.status != 200:
                raise AsrError(f"http_{response.status}")
            data = await response.json()
    return data["transcript"], [{"event": "rest_response", "elapsed_ms": (time.monotonic()-start)*1000}]


def brief(metrics, audio, provider_name, route, new_call):
    def med(field):
        values = [row[field] for row in metrics if row.get(field) is not None]
        return statistics.median(values) if values else None
    billing_field = "billed_session_seconds" if provider_name == "assemblyai" else "billed_audio_seconds"
    seconds = sum(row.get(billing_field) or 0 for row in metrics if row["event"] == "asr_session_end")
    errors = [r.get("reason", "unknown") for r in metrics if r["event"] == "asr_error"]
    # REST doesn't expose billed seconds in its response. Use the accepted file duration estimate.
    seconds = seconds or (audio["duration_s"] if route == "rest" and not errors else 0)
    cost = seconds * (.49/60 if provider_name == "sarvam" else .45/3600)
    accounting = next((row for row in reversed(metrics) if row["event"] == "asr_audio_accounting"), None)
    return {"first_partial_ms": med("first_partial_since_input_ms"), "final_ms": med("since_provider_speech_end_ms"),
            "queue_wait_median_ms": med("queue_wait_ms"), "final_since_input_ms": med("final_since_input_ms"), "connect_or_rest_ms": med("elapsed_ms"),
            "provider_errors": errors, "billed_seconds_or_estimate": seconds, "cost_estimate": cost,
            "incremental_cost_estimate": cost if new_call else 0,
            "currency": "INR" if provider_name == "sarvam" else "USD", "accounting": accounting}


async def campaign(names, ids, concurrency, output):
    sarvam_key, assembly_key = keys()
    cases_by_id = {case["id"]: case for case in json.loads(MANIFEST.read_text())}
    semaphore = asyncio.Semaphore(concurrency)
    CACHE.mkdir(parents=True, exist_ok=True)

    async def one(name, case):
        async with semaphore:
            condition = CAMPAIGN[name]
            provider_name = condition.get("provider", "sarvam")
            selected_key = sarvam_key if provider_name == "sarvam" else assembly_key
            if not selected_key:
                return {"condition": name, "id": case["id"], "language": case["language"], "skipped": "missing credential"}
            pcm, audio = await asyncio.to_thread(prepare, case, condition)
            provider = configure(case, condition, sarvam_key, assembly_key)
            route = condition.get("route", "pipeline")
            packet_ms = condition.get("packet_ms", 100)
            cache = CACHE / (hashlib.sha256(json.dumps([provider_name, route, provider.query, packet_ms,
                audio["audio_sha256"]], sort_keys=True).encode()).hexdigest() + ".json")
            new = not cache.exists()
            if not new:
                data = json.loads(cache.read_text())
                raw, metrics = data["raw"], data["metrics"]
            else:
                try:
                    if route == "rest":
                        raw, metrics = await rest(pcm, provider)
                    else:
                        raw, metrics = await (direct_stream if route == "direct" else client_stream)(pcm, provider, packet_ms)
                except Exception as error:
                    reason = error.reason if isinstance(error, AsrError) else type(error).__name__
                    raw, metrics = "", [{"event": "asr_error", "reason": reason}]
                if raw and not any(row["event"] == "asr_error" for row in metrics):
                    cache.write_text(json.dumps({"raw": raw, "metrics": metrics}, ensure_ascii=False))
            result = await asyncio.to_thread(diagnostics, case, raw)
            return {"condition": name, "id": case["id"], "language": case["language"], "new_request": new,
                    "provider": provider_name, "route": route, "keyterm_count": len(json.loads(provider.query.get("keyterms", "[]"))),
                    "packet_ms": None if route == "rest" else packet_ms, "audio": audio, **result,
                    **brief(metrics, audio, provider_name, route, new)}

    rows = await asyncio.gather(*(one(name, cases_by_id[id]) for name in names for id in ids))
    groups = {}
    for name in names:
        subset = [r for r in rows if r["condition"] == name and "views" in r]
        if not subset:
            groups[name] = {"skipped": "missing credential"}
            continue
        groups[name] = {"configuration": CAMPAIGN[name], "all": average(subset),
                        "languages": {lang: average([r for r in subset if r["language"] == lang])
                                      for lang in sorted({r["language"] for r in subset})},
                        "errors": sum(bool(r["provider_errors"]) for r in subset),
                        "finals": sum(bool(r["raw"]) for r in subset),
                        "first_partial_median_ms": median(subset, "first_partial_ms"),
                        "final_latency_median_ms": median(subset, "final_ms"),
                        "final_since_input_median_ms": median(subset, "final_since_input_ms"),
                        "queue_wait_median_ms": median(subset, "queue_wait_median_ms"),
                        "preprocessing_p95_median_ms": statistics.median(
                            [r["audio"]["preprocessing_p95_ms"] or 0 for r in subset]),
                        "billed_seconds": sum(r["billed_seconds_or_estimate"] for r in subset),
                        "total_cost_estimate": sum(r["cost_estimate"] for r in subset),
                        "incremental_cost_estimate": sum(r["incremental_cost_estimate"] for r in subset),
                        "currency": subset[0]["currency"]}
    data = {"fixture": "existing eSpeak NG synthetic corpus", "reference": REFERENCE,
            "architecture": platform.machine(), "cases": list(ids),
            "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1048576,
            "conditions": groups, "records": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    for name, group in groups.items():
        if "all" in group:
            print(name, group["finals"], "WER", round(group["all"]["scores"]["normalized"]["words"]["error_rate"], 3),
                  "first partial ms", group["first_partial_median_ms"], "errors", group["errors"], flush=True)
        else:
            print(name, group["skipped"], flush=True)


def median(rows, field):
    values = [row[field] for row in rows if row.get(field) is not None]
    return statistics.median(values) if values else None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--conditions", nargs="+", choices=CAMPAIGN, required=True)
    parser.add_argument("--ids", nargs="+", default=CASES)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    asyncio.run(campaign(args.conditions, args.ids, args.concurrency, args.output))
