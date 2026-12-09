"""Per-track preprocessing and the PCM contract for downstream consumers."""

from dataclasses import asdict, dataclass
from time import perf_counter_ns

import numpy as np

from .preprocessing import FRAME_SAMPLES, INPUT_RATE, NoiseMode, RNNoise, SignalLevels
from .resampling import OUTPUT_RATE, StreamingResampler


@dataclass(frozen=True, slots=True)
class AudioSettings:
    noise_mode: NoiseMode = NoiseMode.WEBRTC
    echo_cancellation: bool = True
    auto_gain_control: bool = True
    resample: bool = True

    @classmethod
    def from_query(cls, query):
        def flag(name):
            value = query.get(name, "true")
            if value not in ("true", "false"):
                raise ValueError(f"{name} must be true or false")
            return value == "true"

        return cls(NoiseMode(query.get("noise_mode", NoiseMode.WEBRTC)),
                   flag("echo_cancellation"), flag("auto_gain_control"), flag("resample"))

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True, slots=True)
class PcmChunk:
    samples: np.ndarray
    sample_rate: int
    start_sample: int
    origin_arrival_ns: int


class AudioPipeline:
    def __init__(self, settings, library=None, *, latency_window=100):
        self.settings = settings
        self.latency_window = latency_window
        self.resampler = StreamingResampler() if settings.resample else None
        self.denoiser = RNNoise(library) if settings.noise_mode is NoiseMode.RNNOISE else None
        self.output_rate = OUTPUT_RATE if self.resampler else INPUT_RATE
        self.levels = SignalLevels()
        self.input_samples = 0
        self.output_samples = 0
        self.origin = None
        self.finished = False
        self.times = {"total": [], "input_levels": []}
        if self.resampler:
            self.times["resampling"] = []
        if self.denoiser:
            self.times["rnnoise"] = []

    def chunk(self, pcm):
        if not pcm.size:
            return None
        pcm.setflags(write=False)
        chunk = PcmChunk(pcm, self.output_rate, self.output_samples, self.origin)
        self.output_samples += pcm.size
        return chunk

    def process(self, pcm, arrival_ns):
        if self.finished:
            raise RuntimeError("Audio pipeline is finished")
        if pcm.dtype != np.int16 or pcm.ndim != 1 or not pcm.size:
            raise ValueError("Expected non-empty 48 kHz mono PCM16")
        if self.denoiser and pcm.size != FRAME_SAMPLES:
            raise ValueError("RNNoise requires 10 ms input frames")
        start = perf_counter_ns()
        if self.origin is None:
            self.origin = arrival_ns
        self.input_samples += pcm.size
        levels = self.levels.add(pcm)
        now = perf_counter_ns()
        self.times["input_levels"].append(now - start)
        if self.denoiser:
            pcm = self.denoiser.process(pcm)
            end = perf_counter_ns()
            self.times["rnnoise"].append(end - now)
            now = end
        if self.resampler:
            pcm = self.resampler.process(pcm)
            self.times["resampling"].append(perf_counter_ns() - now)
        chunk = self.chunk(pcm)
        self.times["total"].append(perf_counter_ns() - start)
        latency = self.latency_summary() if len(self.times["total"]) >= self.latency_window else None
        return chunk, levels, latency

    def latency_summary(self):
        if not self.times["total"]:
            return None
        result = {"frames": len(self.times["total"]), "stages_ms": {}}
        for stage, values in self.times.items():
            p50, p95, p99 = np.percentile(values, [50, 95, 99]) / 1e6
            result["stages_ms"][stage] = {"p50": p50, "p95": p95, "p99": p99}
            values.clear()
        if self.resampler:
            result["resampler_pending_ms"] = self.resampler.pending_samples * 1000 / OUTPUT_RATE
        return result

    def finish(self):
        if self.finished:
            return None, None
        self.finished = True
        latency = self.latency_summary()
        try:
            return self.chunk(self.resampler.finish()) if self.resampler else None, latency
        finally:
            if self.denoiser:
                self.denoiser.close()
