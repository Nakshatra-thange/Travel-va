"""An isolated, bounded background consumer for local speech detection."""

import asyncio

from .activity import SpeechActivity
from .vad import Vad


class DetectionStream:
    def __init__(self, model, settings, metric, capacity=24, on_window=None):
        self.vad = Vad(model, settings.start_threshold)
        self.activity = SpeechActivity(settings)
        self.metric = metric
        self.on_window = on_window
        self.queue = asyncio.Queue(maxsize=capacity)
        self.highwater = self.dropped_samples = self.windows = 0
        self.task = asyncio.create_task(self.run())

    def push(self, chunk):
        if self.task.done():
            return
        if self.queue.full():
            discarded = self.queue.get_nowait()
            self.dropped_samples += discarded.samples.size
            self.metric("vad_queue_overflow", dropped_start=discarded.start_sample,
                        dropped_samples=discarded.samples.size)
        self.queue.put_nowait(chunk)
        self.highwater = max(self.highwater, self.queue.qsize())

    async def run(self):
        origin = None
        try:
            while (chunk := await self.queue.get()) is not None:
                if chunk.origin_arrival_ns != origin:
                    origin = chunk.origin_arrival_ns
                    self.activity.reset()
                for window in await asyncio.to_thread(self.vad.push, chunk):
                    self.windows += 1
                    self.metric("vad_probability", start_sample=window.start_sample, end_sample=window.end_sample,
                                probability=window.value, speech=window.speech, inference_ms=window.inference_ms)
                    if self.on_window:
                        self.on_window(window)
                    event = self.activity.observe(window)
                    if event:
                        self.metric(event.kind, sample=event.sample, decision_sample=event.decision_sample,
                                    preroll_start=event.preroll_start,
                                    preroll_samples=len(event.preroll) if event.preroll is not None else 0)
        except Exception as error:
            self.metric("vad_error", reason=type(error).__name__)

    async def close(self):
        try:
            async with asyncio.timeout(3):
                if not self.task.done():
                    await self.queue.put(None)
                await self.task
        except TimeoutError:
            self.metric("vad_error", reason="drain_timeout")
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        finally:
            self.metric("vad_track_end", windows=self.windows, queue_highwater=self.highwater,
                        dropped_samples=self.dropped_samples, trailing_samples=len(self.vad.pending))
