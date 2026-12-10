import unittest

import numpy as np
from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestServer

from perception.assemblyai import AssemblyAIProvider, MODEL
from perception.asr import AsrStream
from transport.pipeline import PcmChunk


class AssemblyAITests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_format_partial_final_latency_and_termination(self):
        packets = []
        updates = []
        metrics = []

        async def handler(request):
            self.assertEqual(request.headers["Authorization"], "test")
            self.assertEqual(request.query["speech_model"], MODEL)
            self.assertEqual(request.query["language_codes"], '["en", "hi"]')
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_json({"type": "Begin"})
            async for message in socket:
                if message.type is WSMsgType.BINARY:
                    packets.append(message.data)
                    if len(packets) == 1:
                        await socket.send_json({"type": "Turn", "turn_order": 0, "transcript": "train",
                                                "end_of_turn": False})
                else:
                    if message.json() == {"type": "Terminate"}:
                        await socket.send_json({"type": "Termination", "audio_duration_seconds": .15,
                                                "session_duration_seconds": .21})
                        break
                    self.assertEqual(message.json(), {"type": "ForceEndpoint"})
                    final = {"type": "Turn", "turn_order": 0, "transcript": "Train from दिल्ली.",
                             "end_of_turn": True, "language_code": "hi", "words": [{"start": 10, "end": 90}]}
                    await socket.send_json(final)
                    await socket.send_json({**final, "transcript": "Duplicate revision"})
            return socket

        app = web.Application()
        app.router.add_get("/", handler)
        async with TestServer(app) as endpoint:
            provider = AssemblyAIProvider("test", endpoint=str(endpoint.make_url("/")))
            stream = AsrStream(provider, updates.append, lambda event, **fields: metrics.append((event, fields)))
            pcm = np.arange(2050, dtype=np.int16)
            stream.push(PcmChunk(pcm, 16000, 100, 0))
            await stream.close()
        self.assertEqual([len(x) for x in packets], [3200, 1600])
        self.assertEqual(b"".join(packets)[:pcm.nbytes], pcm.astype("<i2").tobytes())
        self.assertEqual(b"".join(packets)[pcm.nbytes:], bytes(700))
        final, = [event for event in updates if event.kind == "final"]
        self.assertEqual((final.raw, final.start_sample, final.end_sample, final.language),
                         ("Train from दिल्ली.", 260, 1540, "hi"))
        self.assertEqual(next(f["billed_session_seconds"] for event,f in metrics if event == "asr_session_end"), .21)

    def test_startup_status_is_classified_without_logging_message(self):
        from perception.assemblyai import startup_error
        error = startup_error({"error": "Too many concurrent sessions; private provider data"}, 4008)
        self.assertEqual((error.reason, error.retry), ("assembly_concurrency_429", True))
        self.assertEqual(startup_error({"error": "Insufficient credit"}, 4002).reason, "assembly_quota")
