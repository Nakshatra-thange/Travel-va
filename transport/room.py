import asyncio
import math
import time
from contextlib import aclosing
from array import array

from google.protobuf.json_format import MessageToDict
from livekit import rtc
import numpy as np

from .pipeline import AudioPipeline, AudioSettings
from .preprocessing import INPUT_RATE, NoiseMode


async def consume(stream, emit, track_sid, on_frame=None):
    started = time.monotonic_ns()
    previous = None
    window = started
    count = 0
    gaps = []

    def report_gaps():
        if gaps:
            p50, p95, p99 = np.percentile(gaps, [50, 95, 99]).tolist()
            emit("delivery_gaps", track_sid=track_sid, intervals=len(gaps), p50_ms=p50, p95_ms=p95,
                 p99_ms=p99, max_ms=max(gaps), **{f"over_{ms}ms": sum(gap > ms for gap in gaps)
                                              for ms in (20, 50, 100)})
            gaps.clear()

    try:
        async for event in stream:
            now = time.monotonic_ns()
            frame = event.frame
            if previous is None:
                emit("first_frame", track_sid=track_sid, since_subscription_ms=(now - started) / 1e6)
            emit("frame", track_sid=track_sid, arrival_ns=now, sample_rate=frame.sample_rate,
                 channels=frame.num_channels, samples_per_channel=frame.samples_per_channel,
                 duration_ms=1000 * frame.samples_per_channel / frame.sample_rate,
                 interarrival_ms=None if previous is None else (now - previous) / 1e6)
            if previous is not None:
                gaps.append((now - previous) / 1e6)
            previous = now
            count += 1
            if now - window >= 1_000_000_000:
                emit("frame_rate", track_sid=track_sid, frames_per_second=count * 1e9 / (now - window))
                report_gaps()
                window, count = now, 0
            if on_frame is not None:
                await on_frame(frame, now)
    finally:
        report_gaps()
        await stream.aclose()


class Session:
    def __init__(self, config, metrics, name, identity, tone=False, audio_settings=AudioSettings(), rnnoise_library=None, on_audio=None,
                 debug=None):
        self.config = config
        self.metrics = metrics
        self.name = name
        self.identity = identity
        self.tone_enabled = tone
        self.simulated_agent = False
        self.voice_agent = None
        self.preconnect_tts = False
        self.tts_warm_task = None
        self.pending_voice = None
        self.voice_last_frame_ns = None
        self.voice_frames = 0
        self.response = None
        self.response_task = None
        self.response_source = None
        self.audio_settings = audio_settings
        self.on_audio = on_audio
        self.rnnoise_library = rnnoise_library
        self.debug = debug
        self.room = rtc.Room()
        self.joined = asyncio.Event()
        self.finished = asyncio.Event()
        self.tracks = {}
        self.readers = set()
        self.closing = False
        self.leave_timer = None
        self.room.on("track_subscribed", self.subscribed)
        self.room.on("track_unsubscribed", self.unsubscribed)
        self.room.on("participant_connected", self.participant_connected)
        self.room.on("participant_disconnected", self.participant_disconnected)
        self.room.on("reconnecting", lambda: self.emit("backend_reconnecting"))
        self.room.on("reconnected", lambda: self.emit("backend_reconnected"))
        self.room.on("disconnected", self.disconnected)

    def emit(self, event, **fields):
        self.metrics.emit(event, self.name, **fields)
        if getattr(self, "debug", None) and event != "backend_webrtc":
            self.debug.event(event, **fields)

    def participant_connected(self, participant):
        if participant.identity == self.identity:
            if self.leave_timer is not None:
                self.leave_timer.cancel()
                self.leave_timer = None
            self.joined.set()

    def participant_disconnected(self, participant):
        if participant.identity == self.identity:
            if self.leave_timer is not None:
                self.leave_timer.cancel()
            self.leave_timer = asyncio.get_running_loop().call_later(12, self.finished.set)

    def disconnected(self, reason):
        self.emit("backend_disconnected", reason=str(reason))
        self.finished.set()

    def subscribed(self, track, publication, participant):
        if (self.closing or participant.identity != self.identity or track.kind != rtc.TrackKind.KIND_AUDIO
                or publication.source != rtc.TrackSource.SOURCE_MICROPHONE
                or track.sid in self.tracks):
            return
        if self.response and self.response[1] != track.sid:
            self.cancel_response(self.response[0])
        task = asyncio.create_task(self.receive(track))
        self.tracks[track.sid] = task
        self.readers.add(task)
        task.add_done_callback(self.readers.discard)

    def unsubscribed(self, track, publication, participant):
        task = self.tracks.pop(track.sid, None)
        if task:
            task.cancel()

    async def receive(self, track):
        pipeline = None
        stats = None
        submitted = None
        wait_ms = []
        expected_sample = 0

        def run(pcm, arrival_ns, submitted_ns):
            waiting = (time.monotonic_ns() - submitted_ns) / 1e6
            return *pipeline.process(pcm, arrival_ns), waiting

        def report_wait():
            if wait_ms:
                p50, p95, p99 = np.percentile(wait_ms, [50, 95, 99]).tolist()
                self.emit("worker_wait", track_sid=track.sid, frames=len(wait_ms),
                          p50_ms=p50, p95_ms=p95, p99_ms=p99, max_ms=max(wait_ms))
                wait_ms.clear()

        async def deliver(chunk):
            nonlocal expected_sample
            if chunk is None:
                return
            if chunk.start_sample != expected_sample:
                self.emit("sample_discontinuity", track_sid=track.sid, expected=expected_sample,
                          observed=chunk.start_sample)
            if expected_sample == 0:
                self.emit("first_pcm_output", track_sid=track.sid,
                          since_first_input_ms=(time.monotonic_ns() - chunk.origin_arrival_ns) / 1e6)
            expected_sample = chunk.start_sample + chunk.samples.size
            if self.on_audio is not None:
                await self.on_audio(self.name, track.sid, chunk)

        async def preprocess(frame, arrival_ns):
            nonlocal submitted
            if frame.sample_rate != INPUT_RATE or frame.num_channels != 1:
                raise ValueError("Unexpected LiveKit PCM format")
            pcm = np.frombuffer(frame.data, dtype=np.int16)
            if getattr(self, "debug", None):
                self.debug.record_audio(
                    "backend_received_pcm", pcm.tobytes(), frame.sample_rate, track_id=track.sid,
                    arrival_ns=arrival_ns, num_samples=len(pcm),
                )
            submitted = asyncio.create_task(asyncio.to_thread(run, pcm, arrival_ns, time.monotonic_ns()))
            chunk, levels, latency, waiting = await asyncio.shield(submitted)
            wait_ms.append(waiting)
            if len(wait_ms) >= 100:
                report_wait()
            submitted = None
            if levels:
                self.emit("audio_input_levels", track_sid=track.sid, **levels)
            if latency:
                self.emit("preprocessing_latency", track_sid=track.sid, **latency)
            await deliver(chunk)

        try:
            pipeline = AudioPipeline(self.audio_settings, self.rnnoise_library)
            stream = rtc.AudioStream.from_track(
                track=track, sample_rate=INPUT_RATE, num_channels=1, capacity=8,
                frame_size_ms=10 if self.audio_settings.noise_mode is NoiseMode.RNNOISE else None,
            )
            stats = asyncio.create_task(self.track_stats(track))
            self.emit("preprocessing_mode", track_sid=track.sid,
                      output_rate=pipeline.output_rate, **self.audio_settings.as_dict())
            await consume(stream, self.emit, track.sid, preprocess)
        except Exception as error:
            self.emit("audio_error", error_type=type(error).__name__)
        finally:
            if self.tracks.get(track.sid) is asyncio.current_task():
                self.tracks.pop(track.sid)
            if stats:
                stats.cancel()
                await asyncio.gather(stats, return_exceptions=True)
            if pipeline:
                try:
                    # On cancellation, finish the in-flight worker before draining the filter.
                    pending_chunk = None
                    if submitted is not None:
                        result = (await asyncio.gather(submitted, return_exceptions=True))[0]
                        if isinstance(result, BaseException):
                            self.emit("audio_error", error_type=type(result).__name__)
                        else:
                            pending_chunk, levels, latency, waiting = result
                            wait_ms.append(waiting)
                            if levels:
                                self.emit("audio_input_levels", track_sid=track.sid, **levels)
                            if latency:
                                self.emit("preprocessing_latency", track_sid=track.sid, **latency)
                    tail, latency = await asyncio.to_thread(pipeline.finish)
                    if latency:
                        self.emit("preprocessing_latency", track_sid=track.sid, **latency)
                    await deliver(pending_chunk)
                    await deliver(tail)
                except Exception as error:
                    self.emit("preprocessing_cleanup_error", error_type=type(error).__name__)
                finally:
                    if self.response and self.response[1] == track.sid:
                        await self.stop_response()
                    track_end = getattr(self.on_audio, "track_end", None)
                    if track_end is not None:
                        try:
                            await track_end(self.name, track.sid)
                        except Exception as error:
                            self.emit("speech_cleanup_error", error_type=type(error).__name__)
                    report_wait()
                    self.emit("preprocessing_end", track_sid=track.sid, input_samples=pipeline.input_samples,
                              output_samples=pipeline.output_samples, output_rate=pipeline.output_rate)

    async def track_stats(self, track):
        while True:
            await asyncio.sleep(5)
            try:
                report = await asyncio.wait_for(track.get_stats(), 3)
                for item in report:
                    row = MessageToDict(item)
                    for key in ("inboundRtp", "codec", "candidatePair", "remoteOutboundRtp"):
                        if key in row:
                            self.emit("backend_webrtc", track_sid=track.sid, kind=key, stats=row[key])
            except Exception as error:
                self.emit("stats_error", error_type=type(error).__name__)

    async def connect(self):
        started = time.monotonic()
        token = self.config.token(self.name, "receiver-" + self.name, publish=self.tone_enabled or self.simulated_agent or self.voice_agent is not None)
        await asyncio.wait_for(self.room.connect(self.config.url, token), 15)
        self.emit("backend_connected", elapsed_ms=(time.monotonic() - started) * 1000)
        if self.voice_agent and self.preconnect_tts:
            self.tts_warm_task = asyncio.create_task(self.warm_tts())

    async def warm_tts(self):
        from aiohttp import ClientError
        from voice_agent.providers import ProviderError

        started = time.monotonic()
        try:
            await self.voice_agent.tts.preconnect()
        except (ProviderError, TimeoutError, OSError, ClientError) as error:
            self.emit("voice_tts_preconnect_failed",
                      reason=str(error) if isinstance(error, ProviderError) else type(error).__name__)
        else:
            self.emit("voice_tts_preconnected", elapsed_ms=(time.monotonic()-started)*1000)

    async def wait(self):
        joined = asyncio.create_task(self.joined.wait())
        finished = asyncio.create_task(self.finished.wait())
        tone = None
        try:
            await asyncio.wait((joined, finished), timeout=45, return_when=asyncio.FIRST_COMPLETED)
            if self.joined.is_set() and not self.finished.is_set():
                if self.tone_enabled:
                    tone = asyncio.create_task(self.play_tone())
                await finished
        finally:
            for task in (joined, finished, tone):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (joined, finished, tone) if task is not None),
                                 return_exceptions=True)

    async def play_tone(self):
        source = rtc.AudioSource(48000, 1, queue_size_ms=40)
        publication = None
        try:
            track = rtc.LocalAudioTrack.create_audio_track("smoke-test-tone", source)
            publication = await self.room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            await asyncio.sleep(1)
            for offset in range(0, 48000, 480):
                data = array("h", (int(1800 * math.sin(2 * math.pi * 440 * i / 48000))
                                   for i in range(offset, offset + 480)))
                await source.capture_frame(rtc.AudioFrame(data.tobytes(), 48000, 1, 480))
            await source.wait_for_playout()
            await asyncio.sleep(0.3)
            self.emit("test_tone_sent")
        except Exception as error:
            self.emit("test_tone_error", error_type=type(error).__name__)
        finally:
            try:
                if publication:
                    await self.room.local_participant.unpublish_track(publication.sid)
            finally:
                await source.aclose()

    def schedule_response(self, turn):
        if self.closing or self.response_task is not None:
            return
        manager = self.on_audio.turns[self.name]
        self.response = (turn.generation_id, manager.track)
        self.response_task = asyncio.create_task(self.play_response(manager, turn.generation_id))
        # Also runs if the task was cancelled before its coroutine first executed.
        self.response_task.add_done_callback(self.response_done)

    def response_done(self, task):
        if self.response_task is task:
            if task.cancelled() and self.voice_agent and self.voice_agent.history:
                record = self.voice_agent.history[-1]
                if record["generation_id"] == self.response[0] and record["status"] == "thinking":
                    record["status"] = "interrupted"
                    self.voice_agent.status = "listening"
            self.response_task = self.response = None
            if self.pending_voice:
                pending, self.pending_voice = self.pending_voice, None
                self.schedule_voice(pending)

    def voice_turn_committed(self, turn):
        self.voice_agent.status = "thinking"

    def voice_generation_changed(self, generation):
        if self.response and self.response[0] != generation:
            self.cancel_response(self.response[0])
        if self.voice_agent:
            self.voice_agent.status = "listening"

    def schedule_voice(self, result):
        manager = self.on_audio.turns.get(self.name)
        if (self.closing or not manager or result.session_id != self.name
                or not manager.is_current(result.generation_id)):
            return
        if getattr(self, "debug", None):
            self.debug.event(
                "entity_candidates", entity_candidates=result.entity_candidates,
                canonical_entities=result.canonical_entities, provisional=result.dialogue_state.provisional,
                turn_id=result.turn_id, generation_id=result.generation_id,
            )
            self.debug.event(
                "dialogue_state", dialogue_state=result.dialogue_state.model_dump(mode="json"),
                intent=result.effective_intent, parsed_intent=result.intent.model_dump(mode="json"),
                validated_slots=result.validated_slots.model_dump(mode="json", exclude_none=True),
                clarification=result.clarification.model_dump(mode="json") if result.clarification else None,
                turn_id=result.turn_id, generation_id=result.generation_id,
            )
            self.debug.event(
                "tool_request", tool_arguments=result.tool_arguments.model_dump(mode="json", exclude_none=True) if result.tool_arguments else None,
                tool_result=result.tool_result.model_dump(mode="json") if result.tool_result else None,
                error=result.error, tool_dispatched=result.tool_arguments is not None,
                turn_id=result.turn_id, generation_id=result.generation_id,
            )
        if result.clarification and result.clarification.awaiting_manual_recovery:
            self.voice_agent.status = "listening"
            self.emit("clarification_waiting_for_recovery", generation_id=result.generation_id,
                      turn_id=result.turn_id)
            return
        if self.response_task is not None:
            if self.response and self.response[0] != result.generation_id:
                self.pending_voice = result
                self.cancel_response(self.response[0])
            return
        self.response = (result.generation_id, manager.track)
        self.voice_last_frame_ns = None
        self.voice_frames = 0
        record = self.voice_agent.remember(result)
        self.response_task = asyncio.create_task(self.play_voice(manager, result, record))
        self.response_task.add_done_callback(self.response_done)

    def cancel_response(self, generation):
        if not self.response or self.response[0] != generation or self.response_task.done():
            return False
        if self.response_task.cancelling():
            return False
        self.response_task.cancel()
        if self.response_source:
            self.response_source.clear_queue()
        return True

    def interrupt_response(self, event):
        started = time.monotonic_ns()
        if self.cancel_response(event.generation_id):
            self.emit("turn_playback_cancelled", generation_id=event.generation_id,
                      cancellation_ms=(time.monotonic_ns() - started) / 1e6,
                      frames_submitted=self.voice_frames,
                      last_voice_submit_relative_ms=(self.voice_last_frame_ns-started)/1e6
                      if self.voice_last_frame_ns is not None else None)

    async def stop_response(self):
        task = self.response_task
        if task is not None:
            self.cancel_response(self.response[0])
            await asyncio.gather(task, return_exceptions=True)

    async def play_response(self, manager, generation):
        source = rtc.AudioSource(48000, 1, queue_size_ms=40)
        self.response_source = source
        publication = None
        try:
            track = rtc.LocalAudioTrack.create_audio_track("simulated-agent", source)
            publication = await self.room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            if not manager.start_playback(generation):
                return
            self.emit("turn_playback_started", generation_id=generation)
            # A tone is only a stand-in for generated playback.
            data = array("h", (int(1800 * math.sin(2 * math.pi * 440 * i / 48000))
                               for i in range(480))).tobytes()
            frame = rtc.AudioFrame(data, 48000, 1, 480)
            for _ in range(500):
                await source.capture_frame(frame)
            await source.wait_for_playout()
            self.emit("turn_playback_finished", generation_id=generation)
        except Exception as error:
            self.emit("turn_playback_error", error_type=type(error).__name__)
        finally:
            manager.playback_finished(generation)
            try:
                if publication:
                    await self.room.local_participant.unpublish_track(publication.sid)
            finally:
                await source.aclose()
                self.response_source = None

    async def play_voice(self, manager, result, record):
        from voice_agent.providers import ProviderError

        agent = self.voice_agent
        generation = result.generation_id
        started = time.monotonic_ns()
        source = publication = None
        finished = False
        failure = None

        def current():
            return not self.closing and self.response == (generation, manager.track) and manager.is_current(generation)

        def emit(name, **fields):
            self.emit(name, turn_id=result.turn_id, generation_id=generation, **fields)

        try:
            if not current():
                return
            committed = manager.committed
            emit("voice_response_started", travel_latency_ms=result.latency_ms, travel_stage_clock_ns=result.stage_clock_ns,
                 speech_end_sample=committed.speech_end_sample if committed else None,
                 decision_sample=committed.decision_sample if committed else None)
            languages = tuple(segment.language for segment in committed.finalized_segments) if committed else ()
            async with asyncio.timeout(55):
                reply = await agent.prepare(result, current, record, emit, languages)
                if not reply or not current():
                    return
                if getattr(self, "debug", None):
                    self.debug.event("agent_response_text", display=reply.display, speech=list(reply.speech),
                                     language=reply.language, kind=reply.kind, turn_id=result.turn_id,
                                     generation_id=generation)
                rate = agent.tts.sample_rate
                frame_samples = rate // 100
                frame_bytes = frame_samples * 2
                remainder = b""
                chunk_total = audio_bytes = 0
                tts_begin = time.monotonic_ns()
                previous_chunk = None
                emit("voice_tts_request")

                async def push(data):
                    self.voice_last_frame_ns = time.monotonic_ns()
                    self.voice_frames += 1
                    if getattr(self, "debug", None):
                        self.debug.record_audio(
                            "agent_synthesized_audio", data, rate, track_id=manager.track,
                            frame_index=self.voice_frames, num_samples=len(data)//2,
                            generation_id=generation, turn_id=result.turn_id,
                        )
                    await source.capture_frame(rtc.AudioFrame(data, rate, 1, len(data)//2))
                    if self.voice_frames == 1 and current():
                        record["status"] = agent.status = "speaking"
                        record["latency_ms"]["first_frame_accepted"] = (time.monotonic_ns()-started)/1e6
                        emit("voice_first_frame_accepted", response_ms=record["latency_ms"]["first_frame_accepted"])

                async with aclosing(agent.tts.audio(reply.speech, reply.language)) as audio:
                    async for chunk in audio:
                        if not current():
                            return
                        now = time.monotonic_ns()
                        audio_bytes += len(chunk)
                        chunk_total += 1
                        emit("voice_tts_chunk", bytes=len(chunk),
                             gap_ms=(now-previous_chunk)/1e6 if previous_chunk is not None else None)
                        previous_chunk = now
                        if source is None:
                            record["latency_ms"]["tts_first_audio"] = (now-tts_begin)/1e6
                            record["synthesis"] = getattr(agent.tts, "source", "sarvam-websocket")
                            emit("voice_tts_first_audio", request_ms=record["latency_ms"]["tts_first_audio"],
                                 synthesis=record["synthesis"], fallback_reason=getattr(agent.tts, "fallback_reason", None),
                                 connection_reused=getattr(agent.tts, "connection_reused", None))
                            source = self.response_source = rtc.AudioSource(rate, 1, queue_size_ms=40)
                            track = rtc.LocalAudioTrack.create_audio_track(f"agent-voice-{generation}", source)
                            publication = await self.room.local_participant.publish_track(
                                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
                            if not current() or not manager.start_playback(generation):
                                return
                            emit("voice_track_published")
                        # Carry only the incomplete frame across provider chunks.
                        if remainder:
                            chunk = remainder + chunk
                        complete = len(chunk) // frame_bytes * frame_bytes
                        for offset in range(0, complete, frame_bytes):
                            if not current():
                                return
                            await push(chunk[offset:offset+frame_bytes])
                        remainder = chunk[complete:]
                if not source or not audio_bytes or len(remainder) % 2:
                    raise ProviderError("tts_invalid_pcm")
                elapsed = (time.monotonic_ns()-tts_begin)/1e6
                duration = audio_bytes/(2*rate)
                record["latency_ms"]["tts_stream_complete"] = elapsed
                emit("voice_tts_complete", duration_ms=elapsed, audio_seconds=duration, chunks=chunk_total,
                     realtime_factor=elapsed/(duration*1000))
                if remainder and current():
                    await push(remainder)
                if current():
                    await source.wait_for_playout()
                    if current():
                        finished = True
                        emit("voice_local_playout_drained", frame_count=self.voice_frames)
        except (ProviderError, TimeoutError) as error:
            failure = str(error) if isinstance(error, ProviderError) else "response_timeout"
            emit("voice_response_error", reason=failure)
        except Exception as error:
            failure = "playback_error"
            emit("voice_response_error", reason=failure, error_type=type(error).__name__)
        finally:
            record["status"] = "complete" if finished else "error" if failure else "interrupted"
            if failure:
                record["error"] = failure
            agent.status = "listening"
            manager.playback_finished(generation)
            try:
                if source and not finished:
                    source.clear_queue()
                if publication:
                    async with asyncio.timeout(3):
                        await self.room.local_participant.unpublish_track(publication.sid)
            except Exception as error:
                emit("voice_cleanup_error", error_type=type(error).__name__)
            finally:
                try:
                    if source:
                        await source.aclose()
                finally:
                    self.response_source = None
                emit("voice_response_retired", status=record["status"], frame_count=self.voice_frames)

    async def close(self):
        self.closing = True
        self.pending_voice = None
        if self.tts_warm_task:
            self.tts_warm_task.cancel()
            await asyncio.gather(self.tts_warm_task, return_exceptions=True)
        await self.stop_response()
        if self.voice_agent:
            await self.voice_agent.tts.close()
        if self.leave_timer is not None:
            self.leave_timer.cancel()
        readers = tuple(self.readers)
        for task in readers:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await self.room.disconnect()
