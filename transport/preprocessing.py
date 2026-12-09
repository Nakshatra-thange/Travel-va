"""Shared audio contracts and optional native noise suppression."""

import ctypes
import threading
from enum import StrEnum
from pathlib import Path

import numpy as np

INPUT_RATE = 48_000
FRAME_SAMPLES = 480
RNNOISE_PATH = Path(__file__).resolve().parents[1] / ".native" / "librnnoise.0.dylib"


class NoiseMode(StrEnum):
    OFF = "off"
    WEBRTC = "webrtc"
    RNNOISE = "rnnoise"


class RNNoiseLibrary:
    def __init__(self, path=RNNOISE_PATH):
        self.native = ctypes.CDLL(str(path))
        floats = ctypes.POINTER(ctypes.c_float)
        signatures = {
            "rnnoise_get_frame_size": ((), ctypes.c_int),
            "rnnoise_create": ((ctypes.c_void_p,), ctypes.c_void_p),
            "rnnoise_destroy": ((ctypes.c_void_p,), None),
            "rnnoise_process_frame": ((ctypes.c_void_p, floats, floats), ctypes.c_float),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.native, name)
            function.argtypes = arguments
            function.restype = result
        if self.native.rnnoise_get_frame_size() != FRAME_SAMPLES:
            raise RuntimeError("RNNoise does not use 480-sample frames")


class RNNoise:
    def __init__(self, library):
        self.native = library.native
        self.lock = threading.Lock()
        self.state = self.native.rnnoise_create(None)
        if not self.state:
            raise RuntimeError("Could not allocate RNNoise state")
        self.scratch = np.empty(FRAME_SAMPLES, dtype=np.float32)
        self.pointer = self.scratch.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

    def process(self, pcm):
        if pcm.dtype != np.int16 or pcm.shape != (FRAME_SAMPLES,):
            raise ValueError("RNNoise requires exactly 480 mono int16 samples")
        with self.lock:
            if not self.state:
                raise RuntimeError("RNNoise stream is closed")
            # Native floats use PCM16 amplitude units, without normalization.
            np.copyto(self.scratch, pcm, casting="unsafe")
            self.native.rnnoise_process_frame(self.state, self.pointer, self.pointer)
            np.rint(self.scratch, out=self.scratch)
            np.clip(self.scratch, -32768, 32767, out=self.scratch)
            return self.scratch.astype(np.int16)

    def close(self):
        # A worker may still be finishing a frame after asyncio task cancellation.
        with self.lock:
            if self.state:
                self.native.rnnoise_destroy(self.state)
                self.state = None
