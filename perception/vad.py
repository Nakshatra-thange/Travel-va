"""Silero streaming VAD with state local to one track."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

import numpy as np

MODEL = Path(__file__).resolve().parents[1] / ".native/silero_vad.onnx"
MODEL_HASH = "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3"
WINDOW = 512
CONTEXT = 64
RATE = 16000


def load_model(path=MODEL):
    import onnxruntime as ort

    if sha256(path.read_bytes()).hexdigest() != MODEL_HASH:
        raise ValueError("Unexpected Silero model checksum")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    model = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
    if [entry.name for entry in model.get_inputs()] != ["input", "state", "sr"]:
        raise ValueError("Unexpected Silero model inputs")
    return model


@dataclass(frozen=True, slots=True)
class Probability:
    start_sample: int
    end_sample: int
    value: float
    speech: bool
    inference_ms: float
    samples: np.ndarray


class Vad:
    def __init__(self, model, threshold=.5):
        if not 0 <= threshold <= 1:
            raise ValueError("VAD threshold must be between 0 and 1")
        self.model = model
        self.threshold = threshold
        self.rate = np.array(RATE, np.int64)
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.context = np.zeros(CONTEXT, np.float32)
        self.pending = np.empty(0, np.int16)
        self.next_sample = None
        self.origin = None

    def push(self, chunk):
        if chunk.sample_rate != RATE or chunk.samples.ndim != 1 or chunk.samples.dtype != np.int16:
            raise ValueError("Silero requires mono 16 kHz PCM16")
        if chunk.start_sample != self.next_sample or chunk.origin_arrival_ns != self.origin:
            self.reset()
        self.origin = chunk.origin_arrival_ns
        start = chunk.start_sample - len(self.pending)
        self.next_sample = chunk.start_sample + len(chunk.samples)
        data = np.concatenate((self.pending, chunk.samples)) if len(self.pending) else chunk.samples
        stop = len(data) // WINDOW * WINDOW
        self.pending = data[stop:].copy()
        results = []
        for offset in range(0, stop, WINDOW):
            pcm = data[offset:offset + WINDOW].copy()
            pcm.setflags(write=False)
            normalized = pcm.astype(np.float32) / 32768
            model_input = np.concatenate((self.context, normalized))[None, :]
            started = perf_counter_ns()
            probability, self.state = self.model.run(None, {
                "input": model_input, "state": self.state, "sr": self.rate,
            })
            inference_ms = (perf_counter_ns() - started) / 1e6
            self.context = normalized[-CONTEXT:]
            score = float(probability.item())
            window_start = start + offset
            results.append(Probability(window_start, window_start + WINDOW, score,
                                       score >= self.threshold, inference_ms, pcm))
        return results
