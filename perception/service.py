"""Room-scoped transcript snapshots and audio consumer lifecycle."""

from collections import deque
from dataclasses import asdict

from .asr import AsrStream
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
    def __init__(self, provider):
        self.provider = provider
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
        if key not in self.streams:
            self.streams[key] = AsrStream(self.provider, feed.publish, lambda event, **fields: emit(
                event, track_sid=track, **fields,
            ))
        self.streams[key].push(chunk)

    async def track_end(self, room, track):
        stream = self.streams.pop((room, track), None)
        if stream:
            await stream.close()
            entry = self.feeds.get(room)
            if entry and not stream.failure:
                entry[0].status = "finished"
