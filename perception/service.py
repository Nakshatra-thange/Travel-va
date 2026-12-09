"""Room-scoped transcript snapshots and audio consumer lifecycle."""

import asyncio
from collections import deque
from dataclasses import asdict

from .activity import ActivitySettings
from .asr import AsrStream
from .detection import DetectionStream
from .normalize import normalize


class TranscriptFeed:
    def __init__(self):
        self.finals = deque(maxlen=64)
        self.partial = None
        self.error = None
        self.status = "waiting"

    def publish(self, event):
        if event.kind == "partial":
            self.partial = {**asdict(event), "normalized": normalize(event.raw)}
        elif event.kind == "final":
            self.finals.append({**asdict(event), "normalized": normalize(event.raw)})
            self.partial = None
        elif event.kind == "error":
            self.error = event.raw
            self.status = "error"
            self.partial = None
        elif event.kind == "status":
            self.error = None
            self.status = event.raw
            self.partial = None

    def snapshot(self):
        return dict(finals=list(self.finals), partial=self.partial, status=self.status, error=self.error)


class SpeechService:
    def __init__(self, provider=None, vad_model=None, activity=ActivitySettings()):
        self.provider = provider
        self.vad_model = vad_model
        self.activity = activity
        self.detectors = {}
        self.feeds = {}
        self.streams = {}

    def open_room(self, room, emit):
        self.feeds[room] = (TranscriptFeed(), emit)

    def close_room(self, room):
        self.feeds.pop(room, None)

    def snapshot(self, room):
        entry = self.feeds.get(room)
        return entry[0].snapshot() if entry else None

    async def __call__(self, room, track, chunk):
        feed, emit = self.feeds[room]
        key = (room, track)

        def metric(event, **fields):
            emit(event, track_sid=track, **fields)

        if self.provider is not None:
            if key not in self.streams:
                self.streams[key] = AsrStream(self.provider, feed.publish, metric)
            # The provider sees contiguous PCM before the independent VAD queue.
            self.streams[key].push(chunk)
        if self.vad_model is not None:
            if key not in self.detectors:
                self.detectors[key] = DetectionStream(self.vad_model, self.activity, metric)
            self.detectors[key].push(chunk)

    async def track_end(self, room, track):
        stream = self.streams.pop((room, track), None)
        detector = self.detectors.pop((room, track), None)
        await asyncio.gather(*(item.close() for item in (stream, detector) if item is not None))
        entry = self.feeds.get(room)
        if entry and stream and not stream.failure:
            entry[0].status = "finished"
