"""Room-scoped transcript snapshots and audio consumer lifecycle."""

import asyncio

import numpy as np
from collections import deque
from dataclasses import asdict, replace

from .activity import ActivitySettings
from .asr import AsrStream
from .detection import DetectionStream
from .normalize import normalize
from .turns import State, TurnManager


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
    def __init__(self, provider=None, vad_model=None, activity=ActivitySettings(), turns=None, turn_model=None, travel=None,
                 half_duplex=False):
        self.provider = provider
        self.vad_model = vad_model
        self.activity = activity
        self.turn_settings = turns
        self.turn_model = turn_model
        self.travel = travel
        self.half_duplex = half_duplex
        if turns and turns.mode == "smart-turn" and turn_model is None:
            raise ValueError("Smart Turn mode requires its model")
        self.turn_gates = {}
        self.turns = {}
        self.detectors = {}
        self.feeds = {}
        self.streams = {}
        self.agent_snapshots = {}
        self.generation_handlers = {}
        self.debug_rooms = {}

    def open_room(self, room, emit, on_commit=None, on_interrupt=None, on_travel_result=None,
                  agent_snapshot=None, on_generation=None, debug=None):
        self.feeds[room] = (TranscriptFeed(), emit)
        if debug:
            self.debug_rooms[room] = debug
        if agent_snapshot:
            self.agent_snapshots[room] = agent_snapshot
        if on_generation:
            self.generation_handlers[room] = on_generation
        if self.turn_settings is not None:
            def committed(turn):
                if debug:
                    debug.event(
                        "committed_transcript", transcript=turn.transcript, turn_id=turn.turn_id,
                        generation_id=turn.generation_id, reason=getattr(turn, "reason", None),
                        used_partial=getattr(turn, "used_partial", None), speech_start_sample=turn.speech_start_sample,
                        speech_end_sample=turn.speech_end_sample, decision_sample=turn.decision_sample,
                        raw_history=[getattr(event, "raw", None) for event in turn.raw_history],
                        finalized_segments=[getattr(event, "raw", None) for event in turn.finalized_segments],
                        repairs=[asdict(repair) for repair in turn.repairs] if turn.repairs else [],
                    )
                if self.travel:
                    self.travel.commit(turn, lambda: manager.is_current(turn.generation_id))
                if on_commit:
                    on_commit(turn)

            def interrupted(event):
                if debug:
                    debug.event("interruption", **asdict(event))
                if self.travel:
                    self.travel.interrupt(event)
                if on_interrupt:
                    on_interrupt(event)

            manager = TurnManager(room, self.turn_settings, emit,
                                  committed if self.travel else on_commit,
                                  interrupted if self.travel else on_interrupt)
            self.turns[room] = manager
            if self.travel:
                if debug:
                    self.travel.open(room, on_travel_result, emit, debug=debug.event)
                else:
                    self.travel.open(room, on_travel_result, emit)

    def close_room(self, room):
        self.feeds.pop(room, None)
        debug = self.debug_rooms.pop(room, None)
        if debug:
            debug.close()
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
        debug = self.debug_rooms.get(room)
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
            if debug and event.kind in ("partial", "final"):
                debug.event(
                    "raw_asr_partial" if event.kind == "partial" else "raw_asr_final",
                    raw=event.raw, language=event.language, start_sample=event.start_sample,
                    end_sample=event.end_sample, event_id=event.event_id, confidence=event.confidence,
                    connection_id=event.connection_id, track_id=track,
                )
            elif debug:
                debug.event("asr_status" if event.kind == "status" else "asr_error", raw=event.raw, track_id=track)
            if manager:
                if self.half_duplex and manager.state == State.AGENT_SPEAKING:
                    return
                manager.accept(track, event)
                if self.travel and event.kind == "partial" and manager.transcript.partial:
                    self.travel.invalidate_draft(room, manager.generation, manager.transcript.partial.raw)

        def metric(event, **fields):
            emit(event, track_sid=track, **fields)

        if debug:
            pcm = chunk.samples.astype("<i2", copy=False).tobytes()
            debug.record_audio(
                "resampled_pcm", pcm, chunk.sample_rate, track_id=track,
                start_sample=chunk.start_sample, num_samples=len(chunk.samples),
                origin_arrival_ns=chunk.origin_arrival_ns,
            )
        if self.provider is not None:
            if key not in self.streams:
                def asr_audio(pcm, start_sample, end_sample, *, _key=key):
                    if debug:
                        debug.record_audio(
                            "asr_input_pcm", pcm, 16000, track_id=_key[1],
                            start_sample=start_sample, end_sample=end_sample,
                        )
                self.streams[key] = AsrStream(self.provider, transcript, metric, audio_tap=asr_audio if debug else None)
            # The provider sees contiguous PCM before the independent VAD queue.
            suppress_for_half_duplex = bool(
                self.half_duplex and manager and manager.state == State.AGENT_SPEAKING
            )
            asr_chunk = replace(chunk, samples=np.zeros_like(chunk.samples)) if suppress_for_half_duplex else chunk
            self.streams[key].push(asr_chunk)
        if self.vad_model is not None:
            if key not in self.detectors:
                gate = None
                if self.turn_model is not None:
                    from .smart_turn import SmartTurnGate
                    self.turn_gates[key] = gate = SmartTurnGate(track, manager, self.turn_model, metric)

                def window_ready(window):
                    previous = manager.generation
                    if self.half_duplex and manager.state == State.AGENT_SPEAKING:
                        manager.observe(track, replace(window, value=0.0))
                        manager.floor = max(manager.floor, window.end_sample)
                        return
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
