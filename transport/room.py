import asyncio
import math
import time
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
    def __init__(self, config, metrics, name, identity, tone=False, audio_settings=AudioSettings(), rnnoise_library=None, on_audio=None):
        self.config = config
        self.metrics = metrics
        self.name = name
        self.identity = identity
        self.tone_enabled = tone
        self.simulated_agent = False
        self.response = None
        self.response_task = None
        self.response_source = None
        self.audio_settings = audio_settings
        self.on_audio = on_audio
        self.rnnoise_library = rnnoise_library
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
        token = self.config.token(self.name, "receiver-" + self.name, publish=self.tone_enabled or self.simulated_agent)
        await asyncio.wait_for(self.room.connect(self.config.url, token), 15)
        self.emit("backend_connected", elapsed_ms=(time.monotonic() - started) * 1000)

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
            self.response_task = self.response = None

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
                      cancellation_ms=(time.monotonic_ns() - started) / 1e6)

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

    async def close(self):
        self.closing = True
        await self.stop_response()
        if self.leave_timer is not None:
            self.leave_timer.cancel()
        readers = tuple(self.readers)
        for task in readers:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await self.room.disconnect()
