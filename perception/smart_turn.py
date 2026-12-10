"""Optional Pipecat Smart Turn v3.2 CPU inference on the existing PCM path."""

import asyncio
from collections import deque
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

import numpy as np

from .turns import State
from .vad import RATE, WINDOW

MODEL = Path(__file__).resolve().parents[1] / ".native/smart-turn-v3.2-cpu.onnx"
MODEL_SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"
CONTEXT = 8 * RATE
MIN_SILENCE = 128 * 16
RECHECK = 256 * 16


class SmartTurnModel:
    def __init__(self, path=MODEL):
        import onnxruntime as ort
        from transformers import WhisperFeatureExtractor

        data = Path(path).read_bytes()
        if sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError("Unexpected Smart Turn v3.2 CPU model checksum")
        self.features = WhisperFeatureExtractor(chunk_length=8, return_attention_mask=False)
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(data, sess_options=options, providers=["CPUExecutionProvider"])
        self.slots = asyncio.Semaphore(1)

    def predict(self, pcm):
        audio = pcm[-CONTEXT:].astype(np.float32) / 32768
        audio = np.pad(audio, (CONTEXT - len(audio), 0))
        features = self.features(audio, sampling_rate=RATE, return_tensors="np",
                                 padding="max_length", max_length=CONTEXT, do_normalize=True)
        probability = float(self.session.run(None, {"input_features": features.input_features})[0].item())
        if not np.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError("Invalid Smart Turn probability")
        return probability


class SmartTurnGate:
    """One in-flight request per track, with a shared model worker slot."""

    def __init__(self, track, manager, model, emit):
        self.track, self.manager, self.model, self.emit = track, manager, model, emit
        self.windows = deque(maxlen=CONTEXT // WINDOW)
        self.task = None
        self.anchor = None
        self.last_sample = 0

    def observe(self, window):
        if self.windows and self.windows[-1].end_sample != window.start_sample:
            self.windows.clear()
        self.windows.append(window)
        manager = self.manager
        if manager.track != self.track or manager.state != State.POSSIBLE_END:
            return
        anchor = (manager.generation, manager.end)
        if manager.sample - manager.end < MIN_SILENCE or self.task and not self.task.done():
            return
        if anchor == self.anchor and manager.sample - self.last_sample < RECHECK:
            return
        if manager.prediction and manager.prediction[0] == anchor and manager.prediction[1] is None:
            return
        self.anchor, self.last_sample = anchor, manager.sample
        pcm = np.concatenate([w.samples for w in self.windows if w.end_sample > manager.start])
        self.task = asyncio.create_task(self.infer(anchor, pcm))

    async def infer(self, anchor, pcm):
        probability = None
        try:
            async with self.model.slots:
                if not self.manager.prediction_is_current(self.track, anchor):
                    return
                started = perf_counter_ns()
                probability = await asyncio.to_thread(self.model.predict, pcm)
                self.emit("turn_model_inference", inference_ms=(perf_counter_ns()-started)/1e6,
                          probability=probability, generation_id=anchor[0])
        except Exception as error:
            self.emit("turn_model_error", reason=type(error).__name__)
        self.manager.set_prediction(self.track, anchor, probability)

    async def close(self):
        task = self.task
        if task:
            # The detached track makes late results inert. Let any native
            # inference finish while it still owns the shared worker slot.
            await task
