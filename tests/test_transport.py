import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import jwt
from aiohttp.test_utils import TestClient, TestServer
from livekit import rtc

from transport.config import Config
from transport.metrics import Metrics
from transport.room import Session, consume
from transport.server import ORIGIN, create_app

CONFIG = Config("wss://example.livekit.cloud", "test-key", "s" * 32)
HEADERS = {"Origin": ORIGIN, "Host": "127.0.0.1:8080"}


class ConfigTests(unittest.TestCase):
    def test_missing_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "LIVEKIT_API_KEY, LIVEKIT_API_SECRET"):
                Config.load(Path(tmp) / ".env", {"LIVEKIT_URL": CONFIG.url})

    def test_load_and_reject_insecure_or_injected_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(f"LIVEKIT_API_KEY={CONFIG.key}\nLIVEKIT_API_SECRET={CONFIG.secret}\n")
            self.assertEqual(Config.load(path, {"LIVEKIT_URL": CONFIG.url}), CONFIG)
            for url in ("ws://example.com", "wss://user@example.com", "wss://example.com;evil", "wss://example.com:bad"):
                with self.subTest(url=url), self.assertRaisesRegex(ValueError, "LIVEKIT_URL"):
                    Config.load(path, {"LIVEKIT_URL": url})

    def test_token_signature_scope_expiry_and_grants(self):
        for publish in (False, True):
            claims = jwt.decode(CONFIG.token("sample-room", "sample-user", publish=publish),
                                CONFIG.secret, algorithms=["HS256"], issuer=CONFIG.key)
            self.assertEqual(claims["exp"] - claims["nbf"], 300)
            self.assertEqual(claims["sub"], "sample-user")
            grant = claims["video"]
            self.assertEqual(grant["room"], "sample-room")
            self.assertTrue(grant["roomJoin"])
            self.assertTrue(grant["canSubscribe"])
            self.assertFalse(grant["canPublishData"])
            self.assertEqual(grant["canPublish"], publish)
            self.assertEqual(grant.get("canPublishSources"), ["microphone"] if publish else None)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_pcm_and_frame_metadata(self):
        frame = rtc.AudioFrame.create(48000, 1, 480)

        class Stream:
            aclose = AsyncMock()

            async def __aiter__(self):
                for _ in range(2):
                    yield SimpleNamespace(frame=frame)

        stream = Stream()
        rows = []
        callback = AsyncMock()
        await consume(stream, lambda event, **fields: rows.append((event, fields)), "track", callback)
        self.assertEqual([name for name, _ in rows], ["first_frame", "frame", "frame", "delivery_gaps"])
        self.assertEqual(rows[1][1]["duration_ms"], 10)
        self.assertEqual(rows[1][1]["sample_rate"], 48000)
        self.assertEqual(rows[1][1]["channels"], 1)
        self.assertIsNone(rows[1][1]["interarrival_ms"])
        self.assertGreaterEqual(rows[2][1]["interarrival_ms"], 0)
        self.assertEqual(rows[-1][1]["intervals"], 1)
        self.assertEqual(callback.await_count, 2)
        self.assertIs(callback.await_args.args[0], frame)
        stream.aclose.assert_awaited_once()

    async def test_connection_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            metrics = Metrics(Path(tmp) / "events.jsonl")
            session = Session(CONFIG, metrics, "room", "user")
            with patch.object(session.room, "connect", new_callable=AsyncMock) as connect:
                await session.connect()
                connect.assert_awaited_once()
            session.room.emit("reconnecting")
            session.room.emit("reconnected")
            session.participant_connected(SimpleNamespace(identity="other"))
            self.assertFalse(session.joined.is_set())
            session.participant_connected(SimpleNamespace(identity="user"))
            waiter = asyncio.create_task(session.wait())
            await asyncio.sleep(0)
            self.assertFalse(waiter.done())
            session.participant_disconnected(SimpleNamespace(identity="user"))
            self.assertIsNotNone(session.leave_timer)
            session.participant_connected(SimpleNamespace(identity="user"))
            self.assertIsNone(session.leave_timer)
            session.disconnected("test shutdown")
            await asyncio.wait_for(waiter, 1)
            with patch.object(session.room, "disconnect", new_callable=AsyncMock) as disconnect:
                await session.close()
                disconnect.assert_awaited_once()
            self.assertEqual([metrics.queue.get_nowait()["event"] for _ in range(4)],
                             ["backend_connected", "backend_reconnecting", "backend_reconnected", "backend_disconnected"])

    async def test_token_endpoint_and_graceful_shutdown(self):
        closed = asyncio.Event()

        class FakeSession:
            def __init__(self, config, metrics, name, identity, tone, settings, library, on_audio):
                self.name = name

            async def connect(self):
                pass

            async def wait(self):
                await asyncio.Future()

            async def close(self):
                closed.set()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            async with TestClient(TestServer(create_app(CONFIG, metrics_path=path, session_factory=FakeSession))) as client:
                async with client.post("/token", headers={"Host": HEADERS["Host"]}) as response:
                    self.assertEqual(response.status, 403)
                async with client.post("/token?noise_mode=unknown", headers=HEADERS) as response:
                    self.assertEqual(response.status, 400)
                async with client.post("/token?noise_mode=off&resample=false", headers=HEADERS) as response:
                    self.assertEqual(response.status, 200)
                    result = await response.json()
                    self.assertEqual(result["audio"], dict(noise_mode="off", resample=False,
                                                           echo_cancellation=True, auto_gain_control=True))
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertNotIn(CONFIG.secret, json.dumps(result))
                async with client.post("/metrics/" + result["session"], headers=HEADERS,
                                       json={"event": "capture", "channels": 1, "extra": "ignore",
                                             "echo_cancellation_requested": False, "echo_cancellation": True,
                                             "noise_suppression_requested": False, "noise_suppression": True}) as response:
                    self.assertEqual(response.status, 204)
            self.assertTrue(closed.is_set())
            row = json.loads(path.read_text().splitlines()[0])
            self.assertEqual(row["event"], "browser_capture")
            self.assertEqual(row["channels"], 1)
            self.assertIs(row["echo_cancellation_requested"], False)
            self.assertIs(row["echo_cancellation"], True)
            self.assertIs(row["noise_suppression_requested"], False)
            self.assertIs(row["noise_suppression"], True)
            self.assertNotIn("extra", row)

    async def test_receiver_flushes_output_during_graceful_shutdown(self):
        chunks = []
        got_frame = asyncio.Event()
        frame = rtc.AudioFrame.create(48000, 1, 480)

        class Stream:
            aclose = AsyncMock()

            async def __aiter__(self):
                for _ in range(3):
                    yield SimpleNamespace(frame=frame)
                got_frame.set()
                await asyncio.Future()

        async def on_audio(room, track, chunk):
            self.assertEqual((room, track), ("room", "track"))
            chunks.append(chunk)

        with tempfile.TemporaryDirectory() as tmp:
            metrics = Metrics(Path(tmp) / "events.jsonl")
            session = Session(CONFIG, metrics, "room", "user", on_audio=on_audio)
            track = SimpleNamespace(sid="track", kind=rtc.TrackKind.KIND_AUDIO)
            publication = SimpleNamespace(source=rtc.TrackSource.SOURCE_MICROPHONE)
            with patch.object(rtc.AudioStream, "from_track", return_value=Stream()), patch.object(
                    session.room, "disconnect", new_callable=AsyncMock):
                session.subscribed(track, publication, SimpleNamespace(identity="user"))
                await asyncio.wait_for(got_frame.wait(), 2)
                await session.close()
            self.assertEqual(sum(chunk.samples.size for chunk in chunks), 480)
            self.assertTrue(all(chunk.sample_rate == 16000 for chunk in chunks))
            self.assertEqual(chunks[-1].start_sample + chunks[-1].samples.size, 480)
            Stream.aclose.assert_awaited_once()
