"""Generate deterministic fixtures and benchmark the offline backend."""

import argparse
import json
import platform
import resource
import time
import wave
from pathlib import Path

import numpy as np

from transport.pipeline import AudioPipeline, AudioSettings
from transport.preprocessing import FRAME_SAMPLES, INPUT_RATE, RNNOISE_PATH, NoiseMode, RNNoiseLibrary

FIXTURES = Path(__file__).with_name("fixtures")
CONFIGURATIONS = {
    "A": AudioSettings(noise_mode=NoiseMode.OFF),
    "B": AudioSettings(),
    "C": AudioSettings(noise_mode=NoiseMode.RNNOISE),
    "D": AudioSettings(noise_mode=NoiseMode.OFF, echo_cancellation=False, auto_gain_control=False),
}
SEED = 42


def pcm16(x):
    return np.clip(np.rint(x), -32768, 32767).astype(np.int16)


def fixtures():
    with wave.open(str(FIXTURES / "clean.wav")) as source:
        assert (source.getframerate(), source.getnchannels(), source.getsampwidth()) == (INPUT_RATE, 1, 2)
        clean = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float64)
    clean = clean[:clean.size // FRAME_SAMPLES * FRAME_SAMPLES]
    random = np.random.default_rng(SEED)
    stationary = random.standard_normal(clean.size)
    nonstationary = random.standard_normal(clean.size)
    nonstationary *= np.resize(np.repeat([.05, 1, .18, .7], 6000), clean.size)

    def mix(noise, snr):
        gain = np.linalg.norm(clean) / np.linalg.norm(noise) * 10**(-snr / 20)
        return pcm16(clean + gain * noise)

    far_end = np.roll(clean, 19307)
    echo = np.zeros_like(clean)
    for delay, gain_db in ((2880, -12), (3936, -18)):
        echo[delay:] += far_end[:-delay] * 10**(gain_db / 20)

    return {
        "clean": pcm16(clean),
        "stationary_10db": mix(stationary, 10),
        "nonstationary_5db": mix(nonstationary, 5),
        "silence": np.zeros(clean.size, np.int16),
        "quiet_minus24db": pcm16(clean * 10**(-24 / 20)),
        "loud_peak_90pct": pcm16(clean * (.9 * 32767 / np.max(np.abs(clean)))),
        "far_end_reference": pcm16(far_end),
        "echo_only": pcm16(echo),
        "double_talk": pcm16(clean + echo),
    }


def run(settings, data, repetitions, library):
    count = sum(len(pcm) // FRAME_SAMPLES for pcm in data.values()) * repetitions
    stream = AudioPipeline(settings, library, latency_window=count + 1)
    maxima = []
    cursor = 0
    cpu_start, wall_start = time.process_time(), time.perf_counter()
    for _ in range(repetitions):
        for pcm in data.values():
            for frame in pcm.reshape(-1, FRAME_SAMPLES):
                chunk, _, _ = stream.process(frame, 0)
                if chunk:
                    assert chunk.start_sample == cursor and chunk.sample_rate == 16000
                    cursor += chunk.samples.size
                maxima.append(stream.resampler.pending_samples)
    tail, summary = stream.finish()
    if tail:
        assert tail.start_sample == cursor
        cursor += tail.samples.size
    elapsed = time.perf_counter() - wall_start
    cpu = time.process_time() - cpu_start
    duration = count * .01
    assert cursor == stream.output_samples == count * 160
    return {
        "settings": settings.as_dict(), "frames": count, "input_seconds": duration,
        "output_samples": cursor, "output_seconds": cursor / 16000,
        "stage_ms": summary["stages_ms"], "wall_rtf": elapsed / duration,
        "cpu_percent_of_one_core": 100 * cpu / elapsed,
        "peak_rss_bytes_process": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if platform.system() == "Darwin" else 1024),
        "median_soxr_pending_ms": float(np.median(maxima)) / 16,
        "max_soxr_pending_ms": max(maxima) / 16,
        "sample_count_error": cursor - count * 160,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--write-fixtures", type=Path)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.repetitions < 1:
        parser.error("repetitions must be positive")
    data = fixtures()
    if options.write_fixtures:
        options.write_fixtures.mkdir(parents=True, exist_ok=True)
        for name, pcm in data.items():
            with wave.open(str(options.write_fixtures / (name + ".wav")), "wb") as output:
                output.setparams((1, 2, INPUT_RATE, 0, "NONE", "not compressed"))
                output.writeframes(pcm.astype("<i2", copy=False).tobytes())
    library = RNNoiseLibrary() if RNNOISE_PATH.is_file() else None
    result = {
        "kind": "offline_backend", "architecture": platform.machine(),
        "python": platform.python_version(), "seed": SEED,
        "fixture_samples": {name: len(pcm) for name, pcm in data.items()},
        "configurations": {
            key: run(settings, data, options.repetitions, library)
            if settings.noise_mode is not NoiseMode.RNNOISE or library else {"skipped": "RNNoise not installed"}
            for key, settings in CONFIGURATIONS.items()
        },
    }
    report = json.dumps(result, indent=2) + "\n"
    if options.output:
        options.output.write_text(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
