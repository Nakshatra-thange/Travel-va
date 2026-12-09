"""Evaluation-only scoring and fixture audit. The Phase 3 scorer remains frozen."""

import argparse
import glob
import hashlib
import json
import re
import shutil
import subprocess
import unicodedata
import wave
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np

from evaluation.perception_benchmark import MANIFEST, NUMBERS, detect_terms, score
from perception.normalize import normalize

RESULTS = Path(__file__).with_name("results")
AUDIO = Path("metrics/speech-fixtures")


def alignment(reference, hypothesis):
    """Minimum edit path with deterministic tie breaks and explicit S/D/I."""
    scores = [[0] * (len(hypothesis) + 1) for _ in range(len(reference) + 1)]
    for i, row in enumerate(scores):
        row[0] = i
    scores[0][:] = range(len(hypothesis) + 1)
    for i, a in enumerate(reference, 1):
        for j, b in enumerate(hypothesis, 1):
            scores[i][j] = min(scores[i-1][j-1] + (a != b), scores[i-1][j] + 1, scores[i][j-1] + 1)
    changes = []
    i, j = len(reference), len(hypothesis)
    while i or j:
        if i and j and scores[i][j] == scores[i-1][j-1] + (reference[i-1] != hypothesis[j-1]):
            if reference[i-1] != hypothesis[j-1]:
                changes.append(("S", reference[i-1], hypothesis[j-1]))
            i -= 1
            j -= 1
        elif i and scores[i][j] == scores[i-1][j] + 1:
            changes.append(("D", reference[i-1], ""))
            i -= 1
        else:
            changes.append(("I", "", hypothesis[j-1]))
            j -= 1
    counts = Counter(step[0] for step in changes)
    return {"S": counts["S"], "D": counts["D"], "I": counts["I"],
            "reference": len(reference), "changes": list(reversed(changes))}


def icu_tool():
    binary = shutil.which("uconv")
    candidates = sorted(glob.glob("/opt/homebrew/opt/icu4c*/bin/uconv"))
    return binary or next(iter(candidates), None)


@lru_cache(maxsize=2048)
def latin(text):
    tool = icu_tool()
    if not tool:
        return None
    result = subprocess.run([tool, "-x", "Devanagari-Latin; Latin-ASCII"],
                            input=text, text=True, check=True, capture_output=True)
    return normalize(result.stdout)


NUMBER_WORDS = (
    ("zero", "शून्य", "shunya"), ("one", "एक", "ek"), ("two", "दो", "do"),
    ("three", "तीन", "teen", "tin"), ("four", "चार", "chaar", "char"),
    ("five", "पाँच", "पांच", "paanch", "panch"), ("six", "छह", "chhe", "che"),
    ("seven", "सात", "saat", "sat"), ("eight", "आठ", "aath"), ("nine", "नौ", "nau"),
    ("ten", "दस", "das"), ("eleven", "ग्यारह"), ("twelve", "बारह", "barah"),
    ("thirteen", "तेरह"), ("fourteen", "चौदह"), ("fifteen", "पंद्रह", "pandrah"),
    ("sixteen", "सोलह"), ("seventeen", "सत्रह"), ("eighteen", "अठारह"),
    ("nineteen", "उन्नीस"), ("twenty", "बीस"),
)
NUM_WORD = {word: i for i, group in enumerate(NUMBER_WORDS) for word in group}
UNITS = {"seat", "seats", "ticket", "tickets", "passenger", "passengers", "berths", "people",
         "adult", "adults", "child", "children", "rupee", "rupees", "march", "april",
         "सीटें", "सीट", "टिकट", "रुपये", "रुपए", "मार्च", "अप्रैल", "वयस्क", "लोग"}


def semantic_numbers(text):
    """Bounded English/Hindi number forms; no fuzzy matching or reference-assisted correction."""
    tokens = normalize(text).split()
    values = []
    index = 0
    while index < len(tokens):
        word = tokens[index]
        numeric = NUMBERS.search(word)
        if numeric:
            values.append(numeric[0])
        elif word in NUM_WORD:
            following = tokens[index + 1:index + 2]
            # Roman Hindi 'do' and ordinary English 'one' need a nearby numeric unit.
            if word in ("do", "one", "char", "sat") and not set(following) & UNITS:
                index += 1
                continue
            value = NUM_WORD[word]
            if following and following[0] in ("hundred", "thousand", "सौ", "हजार", "हज़ार"):
                value *= 100 if following[0] in ("hundred", "सौ") else 1000
                index += 1
                if index + 2 < len(tokens) and tokens[index+1] in NUM_WORD and tokens[index+2] in ("hundred", "सौ"):
                    value += 100 * NUM_WORD[tokens[index+1]]
                    index += 2
            values.append(str(value))
        index += 1
    return values


def diagnostics(case, raw):
    reference = case["reference"]
    norm_ref, norm_hyp = normalize(reference), normalize(raw)
    views = {"raw": (reference, raw), "normalized": (norm_ref, norm_hyp)}
    aligned_ref, aligned_hyp = latin(norm_ref), latin(norm_hyp)
    if aligned_ref is not None:
        views["script_aligned"] = (aligned_ref, aligned_hyp)
    expected, observed = set(case["entities"]), detect_terms(norm_hyp)
    # A city mentioned as part of an airport/station name is not a false critical ID.
    observed = {item for item in observed if not item.startswith("city:") or item in expected}
    ref_numbers, hyp_numbers = semantic_numbers(reference), semantic_numbers(raw)
    numbers = alignment(ref_numbers, hyp_numbers)
    return {
        "reference": reference, "raw": raw, "normalized": norm_hyp,
        "views": {name: {"words": alignment(a.split(), b.split()),
                         "chars": alignment(list("".join(a.split())), list("".join(b.split())))}
                  for name, (a, b) in views.items()},
        "expected_entities": sorted(expected), "observed_entities": sorted(observed),
        "entity_tp": len(expected & observed), "entity_fp": len(observed - expected),
        "entity_fn": len(expected - observed),
        "reference_numbers": ref_numbers, "hypothesis_numbers": hyp_numbers,
        "numeric_matches": len(ref_numbers) - numbers["S"] - numbers["D"],
        "numeric_expected": len(ref_numbers), "numeric_unexpected": numbers["I"],
        "number_sequence_exact": ref_numbers == hyp_numbers,
        "legacy": score(case, raw),
    }


def average(rows):
    report = {}
    for name in rows[0]["views"]:
        views = {}
        for unit in ("words", "chars"):
            totals = {k: sum(row["views"][name][unit][k] for row in rows) for k in ("S", "D", "I", "reference")}
            ref = totals["reference"]
            views[unit] = {**totals, "error_rate": (totals["S"] + totals["D"] + totals["I"]) / ref if ref else None}
        report[name] = views
    counts = {k: sum(row[k] for row in rows) for k in
              ("entity_tp", "entity_fp", "entity_fn", "numeric_matches", "numeric_expected", "numeric_unexpected")}
    tp, fp, fn = (counts[f"entity_{kind}"] for kind in ("tp", "fp", "fn"))
    return dict(cases=len(rows), scores=report, **counts,
                entity_precision=tp/(tp+fp) if tp+fp else None,
                entity_recall=tp/(tp+fn) if tp+fn else None,
                entity_f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,
                entity_unexpected_per_case=fp/len(rows),
                numeric_accuracy=counts["numeric_matches"]/counts["numeric_expected"] if counts["numeric_expected"] else None)


def audio_stats(path):
    with wave.open(str(path)) as audio:
        rate, channels, width, frames = (audio.getframerate(), audio.getnchannels(),
                                        audio.getsampwidth(), audio.getnframes())
        if width != 2:
            raise ValueError("Fixture is not PCM16")
        x = np.frombuffer(audio.readframes(frames), "<i2").astype(np.float64)
    magnitude = np.abs(x.reshape(-1, channels)).max(axis=1)
    live = np.flatnonzero(magnitude >= 32768 * 10**(-50/20))
    return dict(duration_s=frames/rate, sample_rate=rate, channels=channels, samples_per_channel=frames,
                rms=float(np.sqrt(np.mean(x*x)))/32768, peak=float(magnitude.max())/32768,
                clipped=int(np.count_nonzero((x == -32768) | (x == 32767))),
                leading_s=float(live[0])/rate if live.size else None,
                trailing_s=(frames-1-float(live[-1]))/rate if live.size else None,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def audit(output):
    cases = json.loads(MANIFEST.read_text())
    baseline = {row["id"]: row for row in json.loads((RESULTS / "phase3-perception-clean.json").read_text())["records"]}
    rows = []
    version = subprocess.check_output(["espeak-ng", "--version"], text=True).splitlines()[0].split("Data at:")[0].strip()
    for case in cases:
        path = AUDIO / (case["id"] + ".wav")
        wave_info = audio_stats(path)
        voice = "en-in" if case["language"] == "en" else "hi"
        phonemes = subprocess.check_output(["espeak-ng", "-q", "-x", "-v", voice, "--", case["reference"]],
                                           text=True).strip()
        raw = baseline[case["id"]]["raw"]
        result = diagnostics(case, raw)
        for metric in ("word_errors", "words", "char_errors", "chars"):
            assert baseline[case["id"]][metric] == result["legacy"][metric]
        issues = []
        if any("\u0900" <= char <= "\u097f" for char in case["reference"]) and not any("\u0900" <= char <= "\u097f" for char in raw):
            issues.append("Devanagari reference versus Latin hypothesis")
        if result["legacy"]["word_errors"] and not result["legacy"]["char_errors"]:
            issues.append("Different word boundaries with identical space-free text")
        if wave_info["trailing_s"] is not None and wave_info["trailing_s"] < .025:
            issues.append("Low trailing-silence buffer; listen for truncation")
        if "(en)" in phonemes and case["language"] != "en":
            issues.append("Hindi voice switches phonemization for English spans")
        rows.append({"id": case["id"], "language": case["language"], "source": "synthetic_clean",
                     "voice": voice, "generator": version, "audio_path": str(path), "audio": wave_info,
                     "generator_phonemes": phonemes, "review_flags": issues, **result})
    confusion = Counter(tuple(edit) for row in rows for edit in row["views"]["normalized"]["words"]["changes"])
    report = {"hypothesis": "Some legacy WER reflects script and synthetic-pronunciation artifacts.",
              "metric_control": "Same 48 cached original outputs and utterances; no API usage.",
              "aggregate": {"all": average(rows), **{lang: average([r for r in rows if r["language"] == lang])
                                                    for lang in ("en", "hi", "hinglish")}},
              "confusions": [{"edit": list(edit), "count": count} for edit, count in confusion.most_common(30)],
              "records": rows}
    output.mkdir(parents=True, exist_ok=True)
    (output / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    chosen = ["en-01", "en-03", "en-06", "hi-01", "hi-02", "hi-07", "hinglish-01", "hinglish-06", "hinglish-07"]
    review = [dict(id=r["id"], audio_path=r["audio_path"], reference=r["reference"], hypothesis=r["raw"],
                   suspected_issue=r["review_flags"] or ["Listen for synthetic pronunciation and exact words"])
              for r in rows if r["id"] in chosen]
    (output / "listening-review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["aggregate"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=RESULTS / "phase31")
    audit(parser.parse_args().output)
