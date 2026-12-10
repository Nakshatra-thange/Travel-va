import asyncio
import base64
from contextlib import aclosing
from types import SimpleNamespace
import unittest
import shutil
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from pydantic import ValidationError

from evaluation.voice_benchmark import result, score
from transport.room import Session
from travel_intelligence.dialogue import Clarification
from travel_intelligence.registry import Registry
from voice_agent.orchestrator import VoiceAgent
from voice_agent.providers import FallbackSynthesizer, LocalSynthesizer, ProviderError, ResponsePlan, SarvamSynthesizer
from voice_agent.render import GroundedRenderer, select_language


class GroundingTests(unittest.IsolatedAsyncioTestCase):
    async def test_frozen_response_suite(self):
        evaluation = await score()
        self.assertEqual(len(evaluation["cases"]), 42)
        self.assertTrue(evaluation["all_passed"])
        self.assertEqual(evaluation["unsupported_claims"], 0)

    async def test_normal_travel_and_clarification_skip_hosted_llm(self):
        planner = AsyncMock()
        actor = VoiceAgent(Registry(), None, planner)
        for prompt in (result(), result(clarification=Clarification(slot="origin", question="Where?"))):
            reply = await actor.prepare(prompt, lambda: True, actor.remember(prompt), lambda *a, **k: None)
            self.assertIn(reply.kind, ("grounded", "clarification"))
        planner.plan.assert_not_called()

    async def test_language_preference_persists_and_never_drops_validated_fare(self):
        actor = VoiceAgent(Registry(), None)
        prompt = result()
        prompt.committed_transcript += " Please reply in Hindi."
        reply = await actor.prepare(prompt, lambda: True, actor.remember(prompt), lambda *a, **k: None)
        self.assertEqual(reply.language, "hi")
        self.assertIn("INR 4,250", reply.display)
        english = result()
        english.committed_transcript = "Please find the same flight."
        next_reply = await actor.prepare(english, lambda: True, actor.remember(english), lambda *a, **k: None)
        self.assertEqual(next_reply.language, "hi")
        self.assertEqual(select_language("Mujhe a flight chahiye")[0], "hinglish")
        self.assertEqual(select_language("मुझे रेल यात्रा करनी है")[0], "hi")

    async def test_llm_plan_rejects_free_text_references_and_invented_topics(self):
        for value in ({"topic": "support", "reply":"Confirmed fare INR 1"},
                      {"topic": "free_booking"}, {"topic": "baggage", "price": 4250}):
            with self.assertRaises(ValidationError):
                ResponsePlan.model_validate(value)

    async def test_stale_tool_response_and_bad_round_trip_link_are_declined(self):
        prompt = result()
        prompt.tool_arguments.return_date = prompt.tool_arguments.travel_date
        prompt.tool_result.offers[0].paired_offer_ids = ["unverified"]
        self.assertEqual(GroundedRenderer(Registry()).render(prompt, "en").kind, "invalid_result")

    async def test_contextual_entity_resolution_has_no_default_phonetic_work(self):
        with patch("travel_intelligence.registry.ipa") as generator:
            Registry().resolve("Nizamudin", kind="station")
            generator.assert_not_called()


class StreamingAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, abort=False, malformed=False):
        connected = []
        received = []

        async def handler(request):
            self.assertEqual(request.query["model"], "bulbul:v4-flash")
            self.assertEqual(request.query["send_completion_event"], "true")
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            connected.append(ws)
            async for message in ws:
                data = message.json()
                received.append(data["type"])
                if data["type"] == "config":
                    self.assertEqual(data["data"]["output_audio_codec"], "linear16")
                    self.assertEqual(data["data"]["speech_sample_rate"], 24000)
                if data["type"] == "flush":
                    if malformed:
                        payload = "not base64!"
                    else:
                        payload = base64.b64encode(b"\x11\x22"*240).decode()
                    await ws.send_json({"type":"audio","data":{"audio":payload}})
                    await ws.send_json({"type":"event","data":{"event_type":"final"}})
            return ws

        app = web.Application()
        app.router.add_get("/", handler)
        async with TestServer(app) as server:
            synth = SarvamSynthesizer("test-key", str(server.make_url("/")))
            try:
                if malformed:
                    with self.assertRaises(ProviderError):
                        async for _ in synth.audio(("One.",), "en"):
                            pass
                    self.assertIsNone(synth.socket)
                elif abort:
                    async with aclosing(synth.audio(("One.",), "en")) as audio:
                        self.assertEqual(len(await anext(audio)), 480)
                    self.assertIsNone(synth.socket)
                    self.assertFalse(synth.busy)
                    async for _ in synth.audio(("Two.",), "en"):
                        pass
                    self.assertEqual(len(connected), 2)
                else:
                    await synth.preconnect()
                    self.assertEqual(received, [])
                    for language in ("en", "hi"):
                        self.assertEqual([len(chunk) async for chunk in synth.audio(("One.", "Two."), language)], [480])
                    self.assertEqual(len(connected), 1)
                    self.assertTrue(synth.connection_reused)
                    self.assertEqual(received, ["config", "text", "text", "flush"]*2)
            finally:
                await synth.close()

    async def test_room_does_not_repeat_tts_billing_failure(self):
        count = 0

        async def billing_failure(request):
            nonlocal count
            count += 1
            raise web.HTTPPaymentRequired()

        app = web.Application()
        app.router.add_get("/", billing_failure)
        async with TestServer(app) as server:
            synth = SarvamSynthesizer("test-key", str(server.make_url("/")))
            for _ in range(2):
                with self.assertRaisesRegex(ProviderError, "tts_http_402"):
                    _ = [chunk async for chunk in synth.audio(("One.",), "en")]
                self.assertIsNone(synth.http)
            self.assertEqual(count, 1)

    async def test_real_streaming_protocol_and_socket_reuse(self):
        await self.run_stream()

    async def test_cancelled_flush_retires_old_socket(self):
        await self.run_stream(abort=True)

    async def test_invalid_payload_closes_socket(self):
        await self.run_stream(malformed=True)

    @unittest.skipUnless(shutil.which("espeak-ng"), "optional local voice requires eSpeak NG")
    async def test_provider_402_falls_back_to_non_silent_local_pcm(self):
        import numpy as np

        class Failing:
            sample_rate = 24000

            async def audio(self, parts, language):
                if False:
                    yield b""
                raise ProviderError("tts_provider_402")

            async def close(self):
                pass

        synth = FallbackSynthesizer(Failing(), LocalSynthesizer(shutil.which("espeak-ng")))
        data = b"".join([part async for part in synth.audio(("This is a simulated fare.",), "en")])
        self.assertGreater(np.max(np.abs(np.frombuffer(data, "<i2").astype(int))), 100)
        self.assertEqual(synth.source, "local-espeak-batch")
        self.assertEqual(synth.fallback_reason, "tts_provider_402")

    async def test_already_emitted_pcm_never_restarts_from_fallback(self):
        class Partial:
            sample_rate = 24000

            async def audio(self, parts, language):
                yield b"\x01\x00"
                raise ProviderError("tts_lost")

        backup = SimpleNamespace(sample_rate=24000, audio=AsyncMock())
        synth = FallbackSynthesizer(Partial(), backup)
        async with aclosing(synth.audio(("One.",), "en")) as audio:
            self.assertEqual(await anext(audio), b"\x01\x00")
            with self.assertRaisesRegex(ProviderError, "tts_lost"):
                await anext(audio)
        backup.audio.assert_not_called()


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_cancellation_clears_audio_and_rejects_late_chunks(self):
        for attempt in range(12):
            with self.subTest(attempt=attempt):
                await self.check_interruption()

    async def check_interruption(self):
        submitted = asyncio.Event()
        no_more = asyncio.Event()
        source_cleared = []
        frames = []
        events = []
        current = True

        class Synth:
            sample_rate = 24000

            async def audio(self, parts, language):
                try:
                    yield b"\x55\x00"*960
                    await asyncio.Future()
                finally:
                    no_more.set()

        class Source:
            async def capture_frame(self, frame):
                frames.append(frame)
                submitted.set()
                await asyncio.Future()

            def clear_queue(self):
                source_cleared.append(True)

            async def aclose(self):
                pass

        agent = VoiceAgent(Registry(), Synth())
        prompt = result()
        manager = SimpleNamespace(track="mic", committed=None, is_current=lambda gen: current and gen == 1,
                                  start_playback=lambda _: current, playback_finished=lambda _: None)
        session = object.__new__(Session)
        session.on_audio = SimpleNamespace(turns={"frozen": manager})
        session.name, session.closing, session.voice_agent = "frozen", False, agent
        session.pending_voice = session.response = session.response_task = session.response_source = None
        session.room = SimpleNamespace(local_participant=SimpleNamespace(
            publish_track=AsyncMock(return_value=SimpleNamespace(sid="track")), unpublish_track=AsyncMock()))
        session.emit = lambda event, **kw: events.append((event, kw))
        with patch("transport.room.rtc.AudioSource", return_value=Source()), patch(
            "transport.room.rtc.LocalAudioTrack.create_audio_track", return_value=object()
        ):
            session.schedule_voice(prompt)
            await asyncio.wait_for(submitted.wait(), 2)
            active = session.response_task
            current = False
            session.interrupt_response(SimpleNamespace(generation_id=1))
            with self.assertRaises(asyncio.CancelledError):
                await active
            await asyncio.wait_for(no_more.wait(), 1)
            self.assertEqual(len(frames), 1)
            self.assertTrue(source_cleared)
            self.assertEqual(agent.history[-1]["status"], "interrupted")
            self.assertTrue(any(event == "turn_playback_cancelled" for event, _ in events))
            self.assertIsNone(session.response_task)
