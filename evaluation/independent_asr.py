"""Build and score the frozen Phase 3.2 holdout. Audio stays in the ignored cache."""

import argparse
import asyncio
import base64
import hashlib
import json
import random
import re
import statistics
import subprocess
import wave

import numpy as np
import soxr
from aiohttp import ClientSession, ClientTimeout

from evaluation.asr_accuracy import RESULTS, alignment, average, diagnostics, semantic_numbers
from evaluation.asr_experiments import brief, client_stream, configure, keys, synth_noise
from perception.assemblyai import MODEL as ASSEMBLY_MODEL
from transport.config import ROOT

SEED = 320042
CACHE = ROOT / "metrics/phase32"
OUT = RESULTS / "phase32"
MANIFEST = OUT / "manifest-v1.json"
SOURCES = {
    "en": ("Trelis/fleurs-en-test", 647, "transcription", "CC-BY-4.0", "read"),
    "hi": ("Trelis/vistaar-hi-fleurs-test", 418, "text", "CC-BY-4.0", "read"),
    "hinglish": ("dianavdavidson/MUCS-Hinglish", 3136, "transcript", "CC-BY-SA-4.0", "lecture"),
}
VOICES = {
    "en": ("en-IN", "simran_en_customer"),
    "hi": ("hi-IN", "amit_hi_conversational"),
    "hinglish": ("hi-IN", "ishita_enhi_customer"),
}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def decode(path, mono=False):
    # Decode fully, rejecting corruption rather than accepting a partial result.
    args = ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0"]
    if mono:
        args += ["-ac", "1"]
    return np.frombuffer(subprocess.check_output(args + ["-f", "s16le", "-"]), "<i2")


def audio_metadata(path):
    info = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_streams", "-of", "json", str(path)]
    ))["streams"][0]
    rate, channels = int(info["sample_rate"]), info["channels"]
    pcm = decode(path).astype(float)
    duration = pcm.size / (rate * channels)
    if not (0.5 <= duration <= 30 and channels in (1, 2) and 8000 <= rate <= 96000):
        raise ValueError("unexpected_audio_format")
    clipped = np.mean(np.abs(pcm) >= 32767)
    if np.std(pcm) < 15 or clipped > .005:
        raise ValueError("silent_or_clipped")
    reported = info.get("duration")
    if reported and abs(float(reported) - duration) > .15:
        raise ValueError("decoded_duration_mismatch")
    return dict(sample_rate=rate, channels=channels, duration_s=duration, clipped_fraction=float(clipped),
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


async def human(http, language):
    dataset, count, text_key, license_id, style = SOURCES[language]
    offsets = list(range(0, count, 40))
    random.Random(f"{SEED}:{language}").shuffle(offsets)
    used, speakers, selected = set(), set(), []
    failures = []
    for offset in offsets:
        try:
            async with http.get("https://datasets-server.huggingface.co/rows",
                                params=dict(dataset=dataset, config="default", split="test",
                                            offset=offset, length=40)) as response:
                response.raise_for_status()
                page = (await response.json())["rows"]
        except Exception as error:
            failures.append(f"offset {offset}: {type(error).__name__}")
            continue
        random.Random(f"{SEED}:{language}:{offset}").shuffle(page)
        for entry in page:
            row = entry["row"]
            ref, speaker = row[text_key], row.get("speaker_id")
            if not ref or not ref.strip() or ref in used or (speaker and speaker in speakers):
                continue
            if language == "hinglish":
                english = re.findall(r"\b[a-zA-Z]{2,}\b", ref)
                hindi = re.findall(r"[\u0900-\u097f]+", ref)
                if min(len(english), len(hindi)) < 3:
                    continue
            elif language == "hi" and not re.search(r"[\u0900-\u097f]", ref):
                continue
            elif language == "en" and not re.search(r"[a-zA-Z]", ref):
                continue
            index = entry["row_idx"]
            recording = f"human-{language}-{index:04}"
            path = CACHE / "audio" / recording
            try:
                if not path.exists():
                    asset = row["audio"][0]["src"]
                    async with http.get(asset) as response:
                        response.raise_for_status()
                        path.write_bytes(await response.read())
                stats = audio_metadata(path)
            except Exception as error:
                failures.append(f"row {index}: {type(error).__name__}")
                path.unlink(missing_ok=True)
                continue
            selected.append(dict(id=recording, source=f"https://huggingface.co/datasets/{dataset}",
                                 source_row=index, source_split="test", source_id=row.get("segment_id", row.get("id")),
                                 license=license_id, language=language, speaker_id=speaker,
                                 origin="human", speech_style=style, reference=ref,
                                 entities=None, numbers=None, audio=str(path.relative_to(CACHE)), **stats))
            used.add(ref)
            if speaker:
                speakers.add(speaker)
            if len(selected) == 20:
                return selected, failures
    return selected, failures


async def synthetic(http, case, key, semaphore):
    language_code, voice = VOICES[case["language"]]
    path = CACHE / "audio" / case["id"]
    async with semaphore:
        if not path.exists():
            async with http.post("https://api.sarvam.ai/text-to-speech",
                                 headers={"api-subscription-key": key},
                                 json=dict(text=case["reference"], target_language_code=language_code,
                                           speaker=voice, model="bulbul:v4-flash",
                                           speech_sample_rate=24000, output_audio_codec="wav")) as response:
                if response.status != 200:
                    # Retain only status, never request headers or credentials.
                    raise ValueError(f"tts_http_{response.status}")
                path.write_bytes(base64.b64decode((await response.json())["audios"][0]))
        return {**case, "source": "Sarvam Bulbul v4 Flash", "license": "Sarvam account terms",
                "speaker_id": voice, "origin": "synthetic", "speech_style": "read",
                "audio": str(path.relative_to(CACHE)), **audio_metadata(path)}


async def build():
    if MANIFEST.exists():
        raise SystemExit("Manifest already frozen. Use its recorded checksums.")
    (CACHE / "audio").mkdir(parents=True, exist_ok=True)
    prompts = json.loads((OUT / "prompts.json").read_text())
    async with ClientSession(timeout=ClientTimeout(total=18)) as http:
        semaphore = asyncio.Semaphore(3)
        key, _ = keys()
        human_task = asyncio.gather(*(human(http, language) for language in SOURCES))
        tts_task = asyncio.gather(*(synthetic(http, case, key, semaphore) for case in prompts),
                                  return_exceptions=True) if key else None
        human_results = await human_task
        synthetic_results = await tts_task if tts_task else [ValueError("missing_key")] * len(prompts)
    records = [row for group, _ in human_results for row in group]
    records.extend(result for result in synthetic_results if isinstance(result, dict))
    missing = {k: v[1] for k, v in zip(SOURCES, human_results)}
    missing["synthetic"] = {case["id"]: str(result) for case, result in zip(prompts, synthetic_results)
                            if isinstance(result, ValueError)}
    if not records:
        raise SystemExit(f"Dataset acquisition failed: {missing}")
    save(MANIFEST, dict(version=1, seed=SEED, records=records, acquisition_errors=missing))
    print("Frozen", len(records), "recordings", flush=True)


async def restore_public():
    """Restore missing public assets, accepting only byte-identical replacements."""
    records = json.loads(MANIFEST.read_text())["records"]
    (CACHE / "audio").mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(4)
    async with ClientSession(timeout=ClientTimeout(total=18)) as http:
        async def restore(case):
            path = CACHE / case["audio"]
            if case["origin"] != "human" or path.exists():
                return
            async with semaphore:
                dataset, _, text_key, _, _ = SOURCES[case["language"]]
                async with http.get("https://datasets-server.huggingface.co/rows",
                                    params=dict(dataset=dataset, config="default", split="test",
                                                offset=case["source_row"], length=1)) as response:
                    response.raise_for_status()
                    entry, = (await response.json())["rows"]
                row = entry["row"]
                if entry["row_idx"] != case["source_row"] or row[text_key] != case["reference"]:
                    raise ValueError(f"source row changed: {case['id']}")
                async with http.get(row["audio"][0]["src"]) as response:
                    response.raise_for_status()
                    data = await response.read()
                if hashlib.sha256(data).hexdigest() != case["sha256"]:
                    raise ValueError(f"source audio changed: {case['id']}")
                path.write_bytes(data)

        await asyncio.gather(*(restore(case) for case in records))


def validate():
    records = json.loads(MANIFEST.read_text())["records"]
    rows = []
    for case in records:
        pcm, _ = pcm_for(case, None)
        signal = pcm[5120:-19200].astype(float)
        rms = np.sqrt(np.mean(signal ** 2))
        # Flag energetic boundaries for review. A flag can also be steady noise.
        active_start = np.sqrt(np.mean(signal[:160] ** 2)) > rms * .5
        active_end = np.sqrt(np.mean(signal[-160:] ** 2)) > rms * .5
        assert case["reference"].strip() and pcm.dtype == np.int16 and pcm.ndim == 1
        rows.append(dict(id=case["id"], pcm_samples=int(signal.size), checksum_ok=True,
                         active_first_10ms=bool(active_start), active_last_10ms=bool(active_end),
                         source_clip_fraction=case["clipped_fraction"]))
    save(OUT / "audio-validation.json", dict(manifest_sha256=hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
                                            pcm_rate_hz=16000, pcm_channels=1, utterances=rows))
    print("Validated", len(rows), "recordings")


def pcm_for(case, snr):
    path = CACHE / case["audio"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != case["sha256"]:
        raise ValueError(f"audio checksum mismatch: {case['id']}")
    pcm = soxr.resample(decode(path, mono=True), case["sample_rate"], 16000)
    if abs(pcm.size / 16000 - case["duration_s"]) > .02:
        raise ValueError(f"resampling duration mismatch: {case['id']}")
    measured = None
    if snr:
        signal = pcm.astype(float)
        rng = np.random.default_rng(int(hashlib.sha256(case["id"].encode()).hexdigest()[:8], 16))
        noise = synth_noise("fan", pcm.size, rng, 16000)
        noise *= np.linalg.norm(signal) / np.linalg.norm(noise) * 10 ** (-snr / 20)
        gain = min(1, 32000 / np.max(np.abs(signal + noise)))
        pcm = np.rint((signal + noise) * gain).astype("<i2")
        measured = float(20 * np.log10(np.linalg.norm(signal * gain) /
                                       np.linalg.norm(pcm - signal * gain)))
    provider_pcm = np.pad(pcm, (5120, 19200))
    if snr:
        derived = CACHE / "noise" / f"{case['id']}-{snr}db.wav"
        derived.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(derived), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(provider_pcm.astype("<i2", copy=False).tobytes())
    return provider_pcm, measured


def score(case, transcript):
    result = diagnostics({**case, "entities": case["entities"] or []}, transcript)
    result.pop("legacy")
    for units in result["views"].values():
        for edits in units.values():
            ref = edits["reference"]
            edits["error_rate"] = (edits["S"] + edits["D"] + edits["I"]) / ref if ref else None
    for group, names in (("entities", ("expected_entities", "observed_entities", "entity_tp",
                                      "entity_fp", "entity_fn")),
                         ("numbers", ("reference_numbers", "hypothesis_numbers", "numeric_matches",
                                      "numeric_expected", "numeric_unexpected", "number_sequence_exact"))):
        if case[group] is None:
            for name in names:
                result.pop(name)
    if case["numbers"] is not None:
        expected, observed = case["numbers"], semantic_numbers(transcript)
        edits = alignment(expected, observed)
        result.update(reference_numbers=expected, hypothesis_numbers=observed, numeric_expected=len(expected),
                      numeric_matches=len(expected)-edits["S"]-edits["D"], numeric_unexpected=edits["I"],
                      number_sequence_exact=expected == observed)
    return result


def summarize(rows):
    if not rows:
        return {}
    fields = ("entity_tp", "entity_fp", "entity_fn", "numeric_matches", "numeric_expected", "numeric_unexpected")
    report = average([{**dict.fromkeys(fields, 0), **row["score"]} for row in rows])
    if not any("entity_tp" in row["score"] for row in rows):
        report = {k: v for k, v in report.items() if not k.startswith("entity_")}
    if not any("numeric_expected" in row["score"] for row in rows):
        report = {k: v for k, v in report.items() if not k.startswith("numeric_")}
    report["failures"] = sum(bool(row["failure"]) for row in rows)
    report["cost_estimate"] = sum(row["timings"]["cost_estimate"] for row in rows)
    report["reported_billed_seconds"] = sum(row["timings"]["billed_seconds_or_estimate"] for row in rows)
    report["usage_observed"] = sum(row["timings"]["billed_seconds_or_estimate"] > 0 for row in rows)
    report["provider_error_events"] = sum(len(row["timings"]["provider_errors"]) for row in rows)
    report["currency"] = rows[0]["timings"]["currency"]
    for name in ("first_partial_ms", "final_ms", "final_since_input_ms"):
        values = [row["timings"][name] for row in rows if row["timings"][name] is not None]
        report[name] = {"observed": len(values), "median": statistics.median(values) if values else None}
    return report


async def evaluate(which, offline=False):
    manifest = json.loads(MANIFEST.read_text())
    cases = manifest["records"]
    sarvam, assembly = (None, None) if offline else keys()
    provider_name = "assemblyai" if which == "assemblyai" else "sarvam"
    if not offline and not (assembly if provider_name == "assemblyai" else sarvam):
        raise SystemExit(f"{provider_name} credential unavailable")
    rng = random.Random(manifest["seed"])
    if which == "assemblyai":
        # The existing 3.7 Realtime Agent supports English, Hindi and switching between them.
        groups = [[c for c in cases if c["origin"] == "human" and c["language"] == lang] for lang in SOURCES]
        groups.append([c for c in cases if c["origin"] == "synthetic"])
        cases = [c for group, size in zip(groups, (5, 5, 5, 5))
                 for c in rng.sample(group, min(size, len(group)))]
    if which == "noise":
        groups = [[c for c in cases if c["origin"] == "human" and c["language"] == lang] for lang in SOURCES]
        groups.append([c for c in cases if c["origin"] == "synthetic"])
        cases = [c for group, size in zip(groups, (2, 2, 2, 4))
                 for c in rng.sample(group, min(size, len(group)))]
    cache = CACHE / "scores"
    semaphore = asyncio.Semaphore(1 if provider_name == "assemblyai" else 3)

    async def one(case, snr=None):
        async with semaphore:
            pcm, actual = pcm_for(case, snr)
            fingerprint = hashlib.sha256(pcm.tobytes()).hexdigest()
            path = cache / f"v1-{provider_name}-{case['id']}-{snr}-{fingerprint}.json"
            if path.exists():
                row = json.loads(path.read_text())
                row["score"] = score(case, row["score"]["raw"])
                row["timings"]["incremental_cost_estimate"] = 0
            else:
                if offline:
                    raise ValueError(f"cached result missing: {case['id']} ({which}, {snr})")
                provider = configure(case, {"provider": provider_name}, sarvam, assembly)
                raw, metrics = await client_stream(pcm, provider, 100)
                timings = brief(metrics, {"duration_s": pcm.size / 16000}, provider_name, "stream", True)
                accounting = timings["accounting"] or {}
                failure = accounting.get("failure") or ("no_final_transcript" if not raw else None)
                row = dict(id=case["id"], language=case["language"], origin=case["origin"],
                           category=case.get("category"), pcm_sha256=fingerprint, pcm_samples=int(pcm.size),
                           score=score(case, raw), failure=failure, timings=timings,
                           snr_target_db=snr, snr_measured_db=actual)
                save(path, row)
            print(which, case["id"], snr, row["failure"] or "ok", flush=True)
            return row

    rows = await asyncio.gather(*(one(case, snr) for case in cases
                                  for snr in ((10, 5) if which == "noise" else (None,))))
    if which == "noise":
        clean_path = OUT / "clean.json"
        async with asyncio.timeout(600):
            while not clean_path.exists():
                await asyncio.sleep(2)
        clean = {row["id"]: row for row in json.loads(clean_path.read_text())["utterances"]}
        rows.extend(clean[case["id"]] for case in cases)
    comparators = []
    if which == "assemblyai":
        clean = {r["id"]: r for r in json.loads((OUT / "clean.json").read_text())["utterances"]}
        comparators = [clean[row["id"]] for row in rows]
        assert all(a["pcm_sha256"] == b["pcm_sha256"] for a, b in zip(rows, comparators))
    def by_group(records):
        groups = {}
        for origin in ("human", "synthetic"):
            for label in (*SOURCES, "all", "entity", "numeric", "complex"):
                subset = [r for r in records if r["origin"] == origin and
                          label in ("all", r["language"], r["category"])]
                if subset:
                    groups[f"{origin}/{label}"] = summarize(subset)
        return groups

    summaries = {}
    for snr in (None, 10, 5):
        group = [r for r in rows if r["snr_target_db"] == snr]
        summaries.update({f"{group_name}/{snr}": values for group_name, values in by_group(group).items()})
    # Rehydrate prior clean results before comparing with cached artifacts.
    if comparators or which == "noise":
        case_map = {case["id"]: case for case in cases}
        for row in comparators + [row for row in rows if which == "noise" and row["snr_target_db"] is None]:
            row["score"] = score(case_map[row["id"]], row["score"]["raw"])
    model = ASSEMBLY_MODEL if which == "assemblyai" else "saaras:v4"
    paired = [(a, b) for a, b in zip(rows, comparators) if not a["failure"] and not b["failure"]]
    options = (dict(language_codes=["en", "hi"]) if which == "assemblyai"
               else dict(language="auto", mode="codemix", stream_type="fast"))
    save(OUT / f"{which}.json", dict(
        provider=provider_name, model=model, config=dict(**options, packet_ms=100, rate_hz=16000, channels=1,
                                                       resampler="SoXR", rnnoise=False, keyterms=False),
        manifest_sha256=hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
        summaries=summaries, utterances=rows, matched_sarvam=by_group(comparators),
        jointly_completed=dict(assemblyai=by_group([a for a, _ in paired]),
                               sarvam=by_group([b for _, b in paired])),
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "restore-public", "validate", "clean", "noise", "assemblyai"))
    parser.add_argument("--offline", action="store_true", help="Re-score cached provider outputs only")
    options = parser.parse_args()
    mode = options.mode
    if mode == "validate":
        validate()
    else:
        command = {"build": build, "restore-public": restore_public}.get(mode)
        asyncio.run(command() if command else evaluate(mode, offline=options.offline))
