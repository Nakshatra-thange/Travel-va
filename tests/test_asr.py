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
        self.assertEqual([e.raw for e in events], ["listening", "reconnecting", "listening"])
