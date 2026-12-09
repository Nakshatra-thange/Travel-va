"""Stateful conversion of mono PCM16 with explicit sample accounting."""

import numpy as np
import soxr

from .preprocessing import INPUT_RATE

OUTPUT_RATE = 16_000
QUALITY = "LQ"


class StreamingResampler:
    def __init__(self):
        self.stream = soxr.ResampleStream(INPUT_RATE, OUTPUT_RATE, 1, dtype="int16", quality=QUALITY)
        self.reset()

    def reset(self):
        self.stream.clear()
        self.input_samples = 0
        self.output_samples = 0
        self.finished = False

    @property
    def pending_samples(self):
        """Output samples pending inside SoXR because of its algorithmic delay."""
        return self.stream.delay()

    def process(self, pcm):
        if self.finished:
            raise RuntimeError("Resampler is finished")
        if pcm.dtype != np.int16 or pcm.ndim != 1:
            raise ValueError("Resampling requires mono int16 PCM at 48 kHz")
        if not pcm.size:
            return pcm
        result = self.stream.resample_chunk(pcm)
        self.input_samples += pcm.size
        self.output_samples += result.size
        return result

    def finish(self):
        if self.finished:
            return np.empty(0, np.int16)
        result = self.stream.resample_chunk(np.empty(0, np.int16), last=True)
        self.output_samples += result.size
        self.finished = True
        return result
