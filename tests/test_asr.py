import asyncio
import base64
import unittest
from contextlib import asynccontextmanager

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer

from perception.asr import AsrError, AsrStream
from perception.sarvam import SarvamProvider
from transport.pipeline import PcmChunk


class AsrTests(unittest.IsolatedAsyncioTestCase):
    async def test_websocket_audio_order_revisions_finals_and_offsets(self):
        received = bytearray()
        events, metrics = [], []

        async def handle(request):
            self.assertEqual(request.headers["api-subscription-key"], "testing")
            self.assertEqual(request.query["mode"], "codemix")
            self.assertEqual(request.query["sample_rate"], "16000")
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                data = message.json()
                if data["event"] == "audio_input":
                    received.extend(base64.b64decode(data["audio"]))
                    self.assertLessEqual(len(base64.b64decode(data["audio"])), 3200)
                    if len(received) == 3200:
                        for text in ("book", "book", "book a ticket"):
                            await ws.send_json({"event": "transcript.partial", "text": text})
                else:
                    final = {"event": "transcript.final", "text": "book a ticket", "start_s": 0, "end_s": .1}
                    await ws.send_json(final)
                    await ws.send_json(final)
                    await ws.send_json({"event": "session.end", "audio_duration_s": .125})
                    break
            return ws

        app = web.Application()
        app.router.add_get("/", handle)
        async with TestServer(app) as server:
            provider = SarvamProvider("testing", endpoint=str(server.make_url("/")))
            stream = AsrStream(provider, events.append, lambda name, **fields: metrics.append((name, fields)))
            pcm = np.arange(2000, dtype=np.int16)
            for i in range(0, len(pcm), 300):
                stream.push(PcmChunk(pcm[i:i+300], 16000, 100 + i, 0))
            await stream.close()
        self.assertEqual(received, pcm.tobytes())
        transcripts = [event for event in events if event.kind in ("partial", "final")]
        self.assertEqual([(e.kind, e.raw) for e in transcripts],
                         [("partial", "book"), ("partial", "book a ticket"), ("final", "book a ticket")])
        self.assertEqual((transcripts[-1].start_sample, transcripts[-1].end_sample), (100, 1700))
        self.assertTrue(any("first_partial_since_input_ms" in fields for _, fields in metrics))

    async def test_bounded_overflow_and_discontinuity_are_visible(self):
        class Offline:
            @asynccontextmanager
            async def connect(self):
                await asyncio.Future()
                yield

        stream = AsrStream(Offline(), (events := []).append, lambda *a, **k: None, capacity=1)
        stream.push(PcmChunk(np.zeros(4000, np.int16), 16000, 0, 0))
        await stream.close()
        self.assertEqual(events[-1].raw, "audio_queue_overflow")
        self.assertEqual(stream.queue.qsize(), 1)

        stream = AsrStream(Offline(), (events := []).append, lambda *a, **k: None)
        stream.push(PcmChunk(np.zeros(10, np.int16), 16000, 0, 0))
        stream.push(PcmChunk(np.zeros(10, np.int16), 16000, 11, 0))
        await stream.close()
        self.assertEqual(events[-1].raw, "sample_discontinuity")

    async def test_waits_for_provider_and_preserves_startup_pcm(self):
        ready, ended = asyncio.Event(), asyncio.Event()
        send_started, allow_send = asyncio.Event(), asyncio.Event()
        sent, send_times, events = [], [], []

        class DelayedProvider:
            @asynccontextmanager
            async def connect(self):
                await ready.wait()
                yield self

            async def send_audio(self, pcm):
                send_started.set()
                await allow_send.wait()
                sent.append(pcm)
                send_times.append(asyncio.get_running_loop().time())

            async def end(self):
                ended.set()

            async def events(self):
                await ended.wait()
                yield {"kind": "end"}

        stream = AsrStream(DelayedProvider(), events.append, lambda *a, **k: None)
        pcm = np.arange(3400, dtype=np.int16)
        stream.push(PcmChunk(pcm[:3300], 16000, 0, 0))
        await asyncio.sleep(0)
        self.assertEqual((events, sent), ([], []))
        ready.set()
        await asyncio.wait_for(send_started.wait(), 1)
        self.assertEqual([e.raw for e in events], ["provider_ready"])
        self.assertEqual(sent, [])
        allow_send.set()
        stream.push(PcmChunk(pcm[3300:], 16000, 3300, 0))
        await stream.close()
        self.assertEqual(b"".join(sent), pcm.tobytes())
        self.assertGreaterEqual(send_times[1] - send_times[0], .075)
        self.assertEqual([e.raw for e in events], ["provider_ready", "listening"])

    async def test_provider_startup_timeout_is_explicit(self):
        class DelayedProvider:
            @asynccontextmanager
            async def connect(self):
                await asyncio.Future()
                yield

        events = []
        stream = AsrStream(DelayedProvider(), events.append, lambda *a, **k: None)
        stream.STARTUP_SECONDS = .01
        stream.push(PcmChunk(np.zeros(1600, np.int16), 16000, 0, 0))
        await stream.close()
        self.assertEqual([(e.kind, e.raw) for e in events], [("error", "provider_startup_timeout")])
        self.assertEqual(stream.sent_samples, 0)

    async def test_auth_fails_without_retry(self):
        class Unauthenticated:
            attempts = 0

            @asynccontextmanager
            async def connect(self):
                self.attempts += 1
                raise AsrError("http_401")
                yield

        provider = Unauthenticated()
        stream = AsrStream(provider, (events := []).append, lambda *a, **k: None)
        await stream.close()
        self.assertEqual((provider.attempts, events[-1].raw), (1, "http_401"))

    async def test_disconnect_reconnects_without_replaying_sent_audio(self):
        sent = []
        second = asyncio.Event()
        ended = asyncio.Event()

        class Connection:
            def __init__(self, index):
                self.index = index
                self.started = asyncio.Event()

            async def send_audio(self, pcm):
                sent.append((self.index, pcm))
                self.started.set()

            async def end(self):
                ended.set()

            async def events(self):
                if self.index == 0:
                    await self.started.wait()
                    raise AsrError("connection_closed", retry=True)
                await ended.wait()
                yield {"kind": "end"}

        class Provider:
            attempts = 0

            @asynccontextmanager
            async def connect(self):
                attempt = self.attempts
                self.attempts += 1
                if attempt == 1:
                    second.set()
                yield Connection(attempt)

        provider = Provider()
        events = []
        stream = AsrStream(provider, events.append, lambda *a, **k: None)
        stream.push(PcmChunk(np.zeros(1600, np.int16), 16000, 0, 0))
        await asyncio.wait_for(second.wait(), 2)
        stream.push(PcmChunk(np.ones(1600, np.int16), 16000, 1600, 0))
        await stream.close()
        self.assertEqual([index for index, _ in sent], [0, 1])
        self.assertEqual([e.raw for e in events], ["provider_ready", "listening", "reconnecting", "provider_ready", "listening"])

    async def test_service_runs_detection_without_delaying_provider_pcm(self):
        from perception.service import SpeechService

        entered = asyncio.Event()
        sent = []
        finished = asyncio.Event()

        class Connection:
            async def send_audio(self, pcm):
                sent.append(pcm)
                entered.set()

            async def end(self):
                finished.set()

            async def events(self):
                await finished.wait()
                yield {"kind": "final", "text": "Delhi।"}
                yield {"kind": "end", "audio_seconds": .1}

        class Provider:
            @asynccontextmanager
            async def connect(self):
                yield Connection()

        class SlowVad:
            def run(self, _outputs, inputs):
                # Synchronous model wrapper used from the detection worker only.
                import time
                time.sleep(.05)
                return np.array([[.7]], dtype=np.float32), inputs["state"]

        events = []
        service = SpeechService(Provider(), SlowVad())
        service.open_room("room", lambda name, **fields: events.append((name, fields)))
        await service("room", "track", PcmChunk(np.zeros(1600, np.int16), 16000, 0, 0))
        await asyncio.wait_for(entered.wait(), 1)
        self.assertEqual(len(sent[0]), 3200)
        self.assertFalse(any(name == "vad_probability" for name, _ in events))
        await service.track_end("room", "track")
        self.assertFalse(service.streams or service.detectors)
        self.assertEqual(service.snapshot("room")["finals"][0]["normalized"], "delhi")
        summary = next(fields for name, fields in events if name == "asr_audio_accounting")
        self.assertEqual(summary["input_samples"], summary["locally_sent_samples"])
        self.assertEqual(sum(name == "vad_probability" for name, _ in events), 3)

    async def test_provider_finalization_timeout_has_specific_status(self):
        class Connection:
            async def end(self):
                pass

            async def events(self):
                await asyncio.Future()
                yield {"kind": "end"}

        class Provider:
            @asynccontextmanager
            async def connect(self):
                yield Connection()

        events = []
        stream = AsrStream(Provider(), events.append, lambda *a, **k: None)
        stream.FINAL_DRAIN_SECONDS = .02
        await stream.close()
        self.assertEqual(events[-1].raw, "provider_finalization_timeout")
        self.assertTrue(stream.task.done())
