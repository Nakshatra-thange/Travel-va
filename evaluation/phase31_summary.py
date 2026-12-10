"""Build paired confidence intervals and second-pass diagnostics from saved data."""

import json
from pathlib import Path

import numpy as np

from evaluation.asr_accuracy import RESULTS, average, diagnostics
from evaluation.perception_benchmark import MANIFEST

ROOT = RESULTS / "phase31"


def paired(rows, control, treatment, seed=512):
    left = {row["id"]: row for row in rows if row["condition"] == control}
    right = {row["id"]: row for row in rows if row["condition"] == treatment}
    ids = sorted(left.keys() & right.keys())
    if not ids:
        return None
    gen = np.random.default_rng(seed)
    reference = []
    differences = []
    for key in ids:
        base, candidate = (source[key]["views"]["normalized"]["words"] for source in (left, right))
        assert base["reference"] == candidate["reference"]
        reference.append(base["reference"])
        differences.append(sum(candidate[op] - base[op] for op in ("S", "D", "I")))
    sampled = gen.integers(len(ids), size=(10000, len(ids)))
    rates = np.array(differences)[sampled].sum(axis=1) / np.array(reference)[sampled].sum(axis=1)
    return {"pairs": len(ids), "paired_ids": ids, "micro_wer_delta": sum(differences) / sum(reference),
            "bootstrap_95_interval": np.percentile(rates, [2.5, 97.5]).tolist(), "seed": seed,
            "population": "matched synthetic clips only"}


def signal_ablation(profiles, cases):
    from evaluation.asr_experiments import CAMPAIGN, prepare

    results = []
    for row in profiles["records"]:
        settings = CAMPAIGN[row["condition"]]
        case = cases[row["id"]]
        clean, _ = prepare(case, {})
        treated, info = prepare(case, settings)
        # RNNoise clean-speech alignment was measured in Phase 3 near 320 samples at 16 kHz.
        lag = 320 if settings.get("rnnoise") else 0
        start = 5120
        count = round(info["source_samples"] * 16000 / info["source_rate"])
        x = clean[start:start+count].astype(np.float64)
        y = treated[start+lag:start+lag+count].astype(np.float64)
        x -= x.mean()
        y -= y.mean()
        target = np.dot(y, x) / np.dot(x, x) * x
        residual = y - target
        ratio = 10 * np.log10(np.dot(target, target) / np.dot(residual, residual))
        results.append({"condition": row["condition"], "id": row["id"], "input_snr_db": info["measured_input_snr_db"],
                        "output_si_sdr_db": float(ratio), "alignment_samples": lag, "samples": count})
    return results


def summarize(directory=ROOT):
    groups = {}
    measurements = {}
    for name in ("direct", "sarvam-config", "providers", "providers-serial", "assembly-retry", "ablation", "streaming", "keyterms", "expanded"):
        path = directory / (name + ".json")
        if path.exists():
            measurements[name] = json.loads(path.read_text())
            for config, result in measurements[name]["conditions"].items():
                if "all" in result:
                    groups[config] = {"file": path.name, **result}
    matches = {}
    for experiment in ("providers", "providers-serial"):
        if experiment not in measurements:
            continue
        rows = measurements[experiment]["records"]
        for control, treatment in (("sarvam_pipeline", "assembly_agent"), ("fan_10", "assembly_agent_fan")):
            matches[f"{experiment}:{treatment}"] = {"all": paired(rows, control, treatment),
                                  **{lang: paired([r for r in rows if r["language"] == lang], control, treatment)
                                     for lang in ("en", "hi", "hinglish")}}
    if "expanded" in measurements:
        rows = measurements["expanded"]["records"]
        matches["expanded:auto_native"] = {"all": paired(rows, "sarvam_pipeline", "auto_native")}
    direct = measurements["direct"]["records"]
    base = {r["id"]: r for r in direct if r["condition"] == "sarvam_pipeline"}
    rest = {r["id"]: r for r in direct if r["condition"] == "sarvam_rest"}
    browser = []
    cases = {case["id"]: case for case in json.loads(MANIFEST.read_text())}
    for path in sorted(directory.glob("browser-*.json")):
        run = json.loads(path.read_text())
        if run.get("fixture_id") in cases and run["browser"].get("raw"):
            browser.append({"file": path.name, **run, "score": diagnostics(cases[run["fixture_id"]], run["browser"]["raw"])})

    def error(row):
        return sum(row["views"]["normalized"]["words"][key] for key in ("S", "D", "I"))

    # Selecting difficult clips by the reference is diagnostic only.
    hard = sorted(base, key=lambda id: (-error(base[id]), id))[:3]
    random = np.random.default_rng(512).choice(sorted(base), 3, replace=False).tolist()
    diagnostic = {}
    for label, ids in (("oracle_hard", hard), ("seeded_random", random)):
        diagnostic[label] = {
            "ids": ids, "first_pass": average([base[id] for id in ids]),
            "rest_replacement": average([rest[id] for id in ids]),
            "worsened_word_count": sum(error(rest[id]) > error(base[id]) for id in ids),
            "changed_utterances": sum(rest[id]["raw"] != base[id]["raw"] for id in ids),
            "added_rest_roundtrip_median_ms": float(np.median([rest[id]["connect_or_rest_ms"] for id in ids])),
            "estimated_incremental_inr": sum(rest[id]["cost_estimate"] for id in ids),
        }
    billed = {}
    for name, file in measurements.items():
        for row in file["records"]:
            currency = row.get("currency")
            if currency:
                billed[currency] = billed.get(currency, 0) + row["incremental_cost_estimate"]
    data = {"configurations": groups,
            "configurations_by_experiment": {name: part["conditions"] for name, part in measurements.items()},
            "paired_bootstrap": matches, "browser": browser,
            "signal_ablation": signal_ablation(measurements["ablation"], cases) if "ablation" in measurements else [],
            "second_pass_diagnostic": diagnostic, "campaign_incremental_cost_estimates_excluding_browser": billed}
    (directory / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return data


if __name__ == "__main__":
    summarize()
