"""Room-scoped transcript snapshots and audio consumer lifecycle."""

import asyncio
from collections import deque
from dataclasses import asdict

from .activity import ActivitySettings
from .asr import AsrStream
from .detection import DetectionStream
from .normalize import normalize
from .turns import TurnManager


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
    def __init__(self, provider=None, vad_model=None, activity=ActivitySettings(), turns=None, turn_model=None, travel=None):
        self.provider = provider
        self.vad_model = vad_model
        self.activity = activity
        self.turn_settings = turns
        self.turn_model = turn_model
        self.travel = travel
        if turns and turns.mode == "smart-turn" and turn_model is None:
            raise ValueError("Smart Turn mode requires its model")
        self.turn_gates = {}
        self.turns = {}
        self.detectors = {}
        self.feeds = {}
        self.streams = {}
        self.agent_snapshots = {}
        self.generation_handlers = {}

    def open_room(self, room, emit, on_commit=None, on_interrupt=None, on_travel_result=None,
                  agent_snapshot=None, on_generation=None):
        self.feeds[room] = (TranscriptFeed(), emit)
        if agent_snapshot:
            self.agent_snapshots[room] = agent_snapshot
        if on_generation:
            self.generation_handlers[room] = on_generation
        if self.turn_settings is not None:
            def committed(turn):
                if self.travel:
                    self.travel.commit(turn, lambda: manager.is_current(turn.generation_id))
                if on_commit:
                    on_commit(turn)

            def interrupted(event):
                if self.travel:
                    self.travel.interrupt(event)
                if on_interrupt:
                    on_interrupt(event)

            manager = TurnManager(room, self.turn_settings, emit,
                                  committed if self.travel else on_commit,
                                  interrupted if self.travel else on_interrupt)
            self.turns[room] = manager
            if self.travel:
                self.travel.open(room, on_travel_result, emit)

    def close_room(self, room):
        self.feeds.pop(room, None)
        self.agent_snapshots.pop(room, None)
        self.generation_handlers.pop(room, None)
        if self.travel:
            self.travel.close(room)
        manager = self.turns.pop(room, None)
        if manager:
            manager.detach(manager.track)

    def snapshot(self, room):
        entry = self.feeds.get(room)
        if entry is None:
            return None
        snapshot = entry[0].snapshot()
        if room in self.turns:
            manager = self.turns[room]
            snapshot["conversation"] = manager.snapshot()
            if self.travel:
                snapshot["travel"] = self.travel.snapshot(room, manager.is_current)
        if room in self.agent_snapshots:
            snapshot["agent"] = self.agent_snapshots[room]()
        return snapshot

    async def __call__(self, room, track, chunk):
        feed, emit = self.feeds[room]
        key = (room, track)
        manager = self.turns.get(room)
        if manager and key not in self.detectors and key not in self.streams:
            manager.attach(track)
            if self.travel:
                self.travel.invalidate_draft(room, manager.generation)
            feed = TranscriptFeed()
            self.feeds[room] = (feed, emit)

        def transcript(event):
            if manager and manager.track != track:
                return
            feed.publish(event)
            if manager:
                manager.accept(track, event)
                if self.travel and event.kind == "partial" and manager.transcript.partial:
                    self.travel.invalidate_draft(room, manager.generation, manager.transcript.partial.raw)

        def metric(event, **fields):
            emit(event, track_sid=track, **fields)

        if self.provider is not None:
            if key not in self.streams:
                self.streams[key] = AsrStream(self.provider, transcript, metric)
            # The provider sees contiguous PCM before the independent VAD queue.
            self.streams[key].push(chunk)
        if self.vad_model is not None:
            if key not in self.detectors:
                gate = None
                if self.turn_model is not None:
                    from .smart_turn import SmartTurnGate
                    self.turn_gates[key] = gate = SmartTurnGate(track, manager, self.turn_model, metric)

                def window_ready(window):
                    previous = manager.generation
                    manager.observe(track, window)
                    if manager.generation != previous:
                        if self.travel:
                            self.travel.invalidate_draft(room, manager.generation)
                        if handler := self.generation_handlers.get(room):
                            handler(manager.generation)
                    if stable := manager.take_stable_partial():
                        if self.travel:
                            generation = manager.generation
                            self.travel.stage(room, generation, stable, lambda: manager.is_current(generation))
                    if gate:
                        gate.observe(window)

                self.detectors[key] = DetectionStream(self.vad_model, self.activity, metric,
                                                      on_window=window_ready if manager else None)
            self.detectors[key].push(chunk)

    async def track_end(self, room, track):
        stream = self.streams.pop((room, track), None)
        detector = self.detectors.pop((room, track), None)
        manager = self.turns.get(room)
        if manager and manager.track == track:
            manager.detach(track)
            if self.travel:
                self.travel.invalidate_draft(room, manager.generation)
        await asyncio.gather(*(item.close() for item in (stream, detector) if item is not None))
        gate = self.turn_gates.pop((room, track), None)
        if gate:
            await gate.close()
        entry = self.feeds.get(room)
        if entry and stream and not stream.failure and (not manager or manager.track is None):
            entry[0].status = "finished"
