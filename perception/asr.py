"""Bounded continuous PCM streaming and provider-independent transcript events."""

import asyncio
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass
from math import isfinite
from time import monotonic, monotonic_ns
from typing import AsyncContextManager, AsyncIterator, Protocol

import numpy as np


@dataclass(frozen=True, slots=True)
class Transcript:
    kind: str
    raw: str
    language: str | None = None
    start_sample: int | None = None
    end_sample: int | None = None
    event_id: str | None = None
    confidence: float | None = None
    connection_id: int = 0


@dataclass(frozen=True, slots=True)
class AudioPacket:
    pcm: bytes
    start_sample: int
    queued_ns: int

    @property
    def end_sample(self):
        return self.start_sample + len(self.pcm) // 2


class AsrError(Exception):
    def __init__(self, reason, retry=False):
        super().__init__(reason)
        self.reason = reason
        self.retry = retry


class AsrConnection(Protocol):
    async def send_audio(self, pcm: bytes) -> None: ...
    async def end(self) -> None: ...
    def events(self) -> AsyncIterator[dict]: ...


class AsrProvider(Protocol):
    def connect(self) -> AsyncContextManager[AsrConnection]: ...


class AsrStream:
    PACKET_BYTES = 3200
    FINAL_DRAIN_SECONDS = 10
    STARTUP_SECONDS = 3.5

    def __init__(self, provider, on_event, metric, capacity=40, packet_ms=100, audio_tap=None):
        if not isinstance(packet_ms, int) or not 20 <= packet_ms <= 100:
            raise ValueError("ASR packet duration must be an integer between 20 and 100 ms")
        self.packet_bytes = packet_ms * 32
        self.provider = provider
        self.on_event, self.metric = on_event, metric
        self.audio_tap = audio_tap
        self.queue = asyncio.Queue(maxsize=capacity)
        self.capacity = capacity
        self.pending = bytearray()
        self.next_sample = None
        self.pending_start = None
        self.failure = None
        self.closed = False
        self.highwater = 0
        self.first_partial = False
        self.previous_partial = None
        self.first_input_ns = None
        self.input_samples = self.sent_samples = 0
        self.connection_id = 0
        self.task = asyncio.create_task(self.run())

    def enqueue(self, pcm, start):
        packet = AudioPacket(pcm, start, monotonic_ns())
        try:
            self.queue.put_nowait(packet)
        except asyncio.QueueFull:
            self.fail("audio_queue_overflow", start)
            return False
        self.highwater = max(self.highwater, self.queue.qsize())
        return True

    def fail(self, reason, sample):
        if self.failure is None:
            self.failure = reason
            self.metric("asr_error", reason=reason, sample=sample, buffered_packets=self.queue.qsize())
            self.on_event(Transcript("error", reason))
            self.task.cancel()

    def push(self, chunk):
        self.input_samples += len(chunk.samples)
        if self.closed or self.failure:
            return
        if chunk.sample_rate != 16000 or chunk.samples.dtype != np.int16 or chunk.samples.ndim != 1:
            self.fail("invalid_pcm_format", chunk.start_sample)
            return
        if self.next_sample is None:
            self.next_sample = self.pending_start = chunk.start_sample
            self.first_input_ns = monotonic_ns()
        if chunk.start_sample != self.next_sample:
            self.fail("sample_discontinuity", chunk.start_sample)
            return
        self.next_sample += chunk.samples.size
        data = memoryview(chunk.samples.astype("<i2", copy=False)).cast("B")
        while data:
            take = min(len(data), self.packet_bytes - len(self.pending))
            self.pending.extend(data[:take])
            data = data[take:]
            if len(self.pending) == self.packet_bytes:
                if not self.enqueue(bytes(self.pending), self.pending_start):
                    return
                self.pending.clear()
                self.pending_start += self.packet_bytes // 2

    async def close(self):
        if not self.closed and not self.failure:
            self.closed = True
            if self.pending:
                self.enqueue(bytes(self.pending), self.pending_start)
                self.pending.clear()
        try:
            await asyncio.wait_for(asyncio.shield(self.task), self.FINAL_DRAIN_SECONDS + 5)
        except TimeoutError:
            self.fail("drain_timeout", self.next_sample)
            await asyncio.gather(self.task, return_exceptions=True)
        except asyncio.CancelledError:
            # Awaiting an already-cancelled provider task is expected after fail().
            if not self.task.cancelled():
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
                raise
        finally:
            self.metric("asr_audio_accounting", input_samples=self.input_samples,
                        locally_sent_samples=self.sent_samples, queue_highwater=self.highwater,
                        queued_packets=self.queue.qsize(), failure=self.failure)

    async def run(self):
        for attempt in range(2):
            try:
                await self.session()
                return
            except (AsrError, TimeoutError, OSError) as error:
                retry = not isinstance(error, AsrError) or error.retry
                reason = error.reason if isinstance(error, AsrError) else type(error).__name__
                self.metric("asr_error", reason=reason, attempt=attempt + 1,
                            buffered_packets=self.queue.qsize())
                if retry and not self.closed and attempt == 0:
                    self.metric("asr_reconnect", reason=reason)
                    self.on_event(Transcript("status", "reconnecting"))
                    await asyncio.sleep(1 if reason.endswith("_429") else .25)
                else:
                    self.failure = reason
                    self.on_event(Transcript("error", reason))
                    return
            except Exception as error:
                self.failure = type(error).__name__
                self.metric("asr_error", reason=self.failure)
                self.on_event(Transcript("error", self.failure))
                return

    async def session(self):
        self.connection_id += 1
        started = monotonic()
        offset = None
        sent_end = None
        eof = False
        provider_speech_end = None
        previous_partial_text = None
        finals = deque(maxlen=128)
        segment = 0

        async def send(connection):
            nonlocal offset, sent_end, eof
            backlog_started = None
            while True:
                if self.closed and self.queue.empty():
                    self.metric("asr_finalize_request", reason="session_end", last_packet_end_sample=sent_end)
                    await asyncio.wait_for(connection.end(), 3)
                    eof = True
                    return
                try:
                    async with asyncio.timeout(.1):
                        packet = await self.queue.get()
                except TimeoutError:
                    continue
                if offset is None:
                    offset = packet.start_sample
                    if self.queue.qsize():
                        # The provider expects real-time PCM. Avoid dumping the
                        # startup backlog into its socket in one burst.
                        backlog_started = monotonic()
                if backlog_started is not None:
                    delay = backlog_started + (packet.start_sample - offset) / 16000 - monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                submitting = monotonic_ns()
                wait_ms = (submitting - packet.queued_ns) / 1e6
                try:
                    await asyncio.wait_for(connection.send_audio(packet.pcm), 3)
                except (Exception, asyncio.CancelledError):
                    self.metric("asr_audio_unconfirmed", start_sample=packet.start_sample,
                                end_sample=packet.end_sample)
                    raise
                if self.audio_tap:
                    self.audio_tap(packet.pcm, packet.start_sample, packet.end_sample)
                self.metric("asr_audio_send", start_sample=packet.start_sample,
                            end_sample=packet.end_sample, queue_wait_ms=wait_ms, queue_depth=self.queue.qsize(),
                            submission_ms=(monotonic_ns() - submitting) / 1e6)
                if sent_end is None:
                    self.on_event(Transcript("status", "listening"))
                sent_end = packet.end_sample
                self.sent_samples += len(packet.pcm) // 2

        async def receive(connection):
            nonlocal provider_speech_end, previous_partial_text, segment
            async for message in connection.events():
                kind = message["kind"]
                if kind == "speech_start":
                    segment += 1
                    provider_speech_end = None
                    previous_partial_text = None
                elif kind == "speech_end":
                    provider_speech_end = monotonic_ns()
                    self.metric("asr_provider_speech_end", last_packet_end_sample=sent_end)
                elif kind in ("partial", "final"):
                    raw = message["text"]
                    if not raw.strip():
                        continue
                    start, end = message.get("start_sample"), message.get("end_sample")
                    start = offset + start if offset is not None and start is not None else None
                    end = offset + end if offset is not None and end is not None else None
                    event_id = message.get("event_id")
                    if kind == "final":
                        key = ("id", event_id) if event_id else (start, end, raw, segment if start is None else None)
                        if key in finals:
                            continue
                        finals.append(key)
                        previous_partial_text = None
                    elif raw == previous_partial_text:
                        continue
                    else:
                        previous_partial_text = raw
                    now = monotonic_ns()
                    timings = {"last_packet_end_sample": sent_end}
                    if kind == "partial":
                        if not self.first_partial and self.first_input_ns is not None:
                            timings["first_partial_since_input_ms"] = (now - self.first_input_ns) / 1e6
                            self.first_partial = True
                        if self.previous_partial is not None:
                            timings["partial_interval_ms"] = (now - self.previous_partial) / 1e6
                        self.previous_partial = now
                    else:
                        if self.first_input_ns is not None:
                            timings["final_since_input_ms"] = (now - self.first_input_ns) / 1e6
                        if provider_speech_end is not None:
                            timings["since_provider_speech_end_ms"] = (now - provider_speech_end) / 1e6
                            provider_speech_end = None
                    self.metric("asr_transcript", kind=kind, start_sample=start, end_sample=end, **timings)
                    confidence = message.get("confidence")
                    if type(confidence) not in (int, float) or not isfinite(confidence) or not 0 <= confidence <= 1:
                        confidence = None
                    self.on_event(Transcript(kind, raw, message.get("language"), start, end, event_id,
                                             confidence, self.connection_id))
                elif kind == "end":
                    self.metric("asr_session_end", billed_audio_seconds=message.get("audio_seconds"),
                                billed_session_seconds=message.get("session_seconds"))
                    if not self.closed:
                        raise AsrError("unexpected_session_end", retry=True)
                    return
            if not eof:
                raise AsrError("connection_closed", retry=True)
            raise AsrError("missing_session_end")

        try:
            async with AsyncExitStack() as stack:
                startup = asyncio.timeout(self.STARTUP_SECONDS)
                try:
                    async with startup:
                        connection = await stack.enter_async_context(self.provider.connect())
                except TimeoutError:
                    if startup.expired():
                        raise AsrError("provider_startup_timeout") from None
                    raise
                self.metric("asr_connected", elapsed_ms=(monotonic() - started) * 1000)
                self.on_event(Transcript("status", "provider_ready"))
                sender = asyncio.create_task(send(connection))
                receiver = asyncio.create_task(receive(connection))
                try:
                    done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    if sender in done:
                        try:
                            await asyncio.wait_for(receiver, self.FINAL_DRAIN_SECONDS)
                        except TimeoutError:
                            raise AsrError("provider_finalization_timeout") from None
                finally:
                    for task in (sender, receiver):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(sender, receiver, return_exceptions=True)
        except BaseException:
            if sent_end is not None:
                self.metric("asr_connection_interrupted", first_sample=offset, last_sent_sample=sent_end)
            raise
