"""Sample-clock speech activity. Conversational turn state belongs upstream."""

from collections import deque
from dataclasses import dataclass

import numpy as np

from .vad import WINDOW


@dataclass(frozen=True, slots=True)
class ActivitySettings:
    start_threshold: float = .5
    stop_threshold: float = .35
    start_windows: int = 2
    stop_windows: int = 10
    min_speech_samples: int = 1536
    preroll_samples: int = 4096

    def __post_init__(self):
        if not (0 <= self.stop_threshold <= self.start_threshold <= 1
                and self.start_windows >= 1 and self.stop_windows >= 1
                and self.min_speech_samples >= WINDOW
                and 3200 <= self.preroll_samples <= 4800):
            raise ValueError("Invalid speech activity configuration")


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    kind: str
    sample: int
    decision_sample: int
    preroll_start: int | None = None
    preroll: np.ndarray | None = None


class SpeechActivity:
    def __init__(self, settings=ActivitySettings()):
        self.settings = settings
        history_size = settings.preroll_samples + max(
            settings.min_speech_samples, settings.start_windows * WINDOW,
        )
        self.history = deque(maxlen=(history_size + WINDOW - 1) // WINDOW + 1)
        self.reset()

    def reset(self):
        self.history.clear()
        self.active = False
        self.above = self.below = 0
        self.onset = self.last_speech = self.expected = None
        self.previous_end = 0

    def observe(self, window):
        if window.start_sample != self.expected:
            self.reset()
        self.expected = window.end_sample
        self.history.append(window)
        settings = self.settings
        if not self.active:
            if window.value < settings.start_threshold:
                self.above = 0
                return None
            if self.above == 0:
                self.onset = window.start_sample
            self.above += 1
            if (self.above < settings.start_windows
                    or window.end_sample - self.onset < settings.min_speech_samples):
                return None
            self.active = True
            self.below = 0
            self.last_speech = window.end_sample
            start = max(self.onset - settings.preroll_samples, self.previous_end, self.history[0].start_sample)
            end = window.end_sample
            pcm = np.concatenate([
                frame.samples[max(0, start - frame.start_sample):min(len(frame.samples), end - frame.start_sample)]
                for frame in self.history if frame.end_sample > start
            ])
            pcm.setflags(write=False)
            return ActivityEvent("speech_start", self.onset, end, start, pcm)
        if window.value >= settings.stop_threshold:
            self.below = 0
            self.last_speech = window.end_sample
            return ActivityEvent("speech_activity", window.start_sample, window.end_sample)
        self.below += 1
        if self.below >= settings.stop_windows:
            self.previous_end = self.last_speech
            self.active = False
            self.above = 0
            return ActivityEvent("speech_end", self.last_speech, window.end_sample)
        return None
