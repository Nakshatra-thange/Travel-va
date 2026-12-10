import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import wave

from perception.asr import Transcript
from perception.turns import TurnManager, TurnSettings
from transport.debug_recording import RoomDebug
from travel_intelligence.dialogue import TravelDialogue
from test_travel_intelligence import REFERENCE, turn


class DebugRecordingTests(unittest.TestCase):
    def test_explicit_permission_exact_audio_and_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                RoomDebug(directory, "test")
            recording = RoomDebug(directory, "test", consented=True)
            pcm = b"\x02\x00\x05\x00"
            recording.record_audio("asr_input_pcm", pcm, 16000, start_sample=0)
            recording.event("control", nested={"api_key": "never-store-this", "raw": "Bhopal"})
            recording.close()
            self.assertEqual(recording.directory.stat().st_mode & 0o777, 0o700)
            with wave.open(str(recording.directory / "asr_input_pcm.wav")) as source:
                self.assertEqual(source.getframerate(), 16000)
                self.assertEqual(source.readframes(2), pcm)
            events = [json.loads(line) for line in Path(recording.timeline_path).read_text().splitlines()]
            self.assertEqual(events[-2]["nested"], {"api_key": "[redacted]", "raw": "Bhopal"})

    def test_provider_transcript_alone_cannot_start_turn_and_typed_turn_retires_audio(self):
        commits = []
        manager = TurnManager("room", TurnSettings("fixed"), lambda *args, **kwargs: None, commits.append)
        manager.attach("mic")
        manager.accept("mic", Transcript("partial", "ghost speech"))
        for start in range(0, 20000, 512):
            manager.observe("mic", SimpleNamespace(start_sample=start, end_sample=start+512, value=.01))
        manager.accept("mic", Transcript("final", "ghost speech", end_sample=16000))
        self.assertEqual(commits, [])
        manager.submit_text("Bhopal")
        manager.accept("mic", Transcript("final", "stale", end_sample=16000))
        self.assertEqual([turn.transcript for turn in commits], ["Bhopal"])
        self.assertIsNone(manager.start)
        self.assertFalse(manager.staged)


class BhopalDialogueTests(unittest.IsolatedAsyncioTestCase):
    async def test_english_hinglish_and_bare_destination(self):
        for index, prompts in enumerate((
            ("I want to book a flight from Pune to Bhopal tomorrow.",),
            ("Mujhe kal Pune se Bhopal jaana hai, flight se.",),
            ("I want a flight from Pune.", "Bhopal.", "Tomorrow.", "Actually, make it three passengers."),
        )):
            dialogue = TravelDialogue("sample")
            rows = [await dialogue.consume(turn(text, n), lambda: True, REFERENCE)
                    for n, text in enumerate(prompts, 1)]
            self.assertEqual(rows[-1].canonical_entities, {"origin": "iata:PNQ", "destination": "iata:BHO"})
            self.assertTrue(rows[-1].tool_result.offers)
            if index == 2:
                self.assertEqual([row.clarification.slot for row in rows[:2]], ["destination", "travel_date"])
                self.assertTrue(all(row.tool_arguments is None for row in rows[:2]))
                self.assertEqual(rows[-1].validated_slots.passengers, 3)
                self.assertEqual(rows[2].validated_slots.travel_date, rows[3].validated_slots.travel_date)

    async def test_unresolved_names_exhaust_then_valid_typed_answer_recovers(self):
        dialogue = TravelDialogue("sample")
        prompts = ("I want a flight from Pune tomorrow.", "Zzzunknown.", "Zzzunknown.", "Zzzunknown.")
        rows = [await dialogue.consume(turn(text, n), lambda: True, REFERENCE)
                for n, text in enumerate(prompts, 1)]
        self.assertTrue(all(row.tool_arguments is None for row in rows))
        self.assertEqual([row.clarification.attempts for row in rows], [1, 2, 3, 3])
        self.assertTrue(rows[-1].clarification.awaiting_manual_recovery)
        result = await dialogue.consume(turn("B H O P A L", 5, reason="text_input"), lambda: True, REFERENCE)
        self.assertEqual(result.tool_arguments.destination, "iata:BHO")


class HalfDuplexTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_audio_mask_preserves_samples_and_normal_mode(self):
        from unittest.mock import Mock, patch

        import numpy as np

        from perception.service import SpeechService
        from perception.turns import State
        from transport.pipeline import PcmChunk

        pcm = np.full(1600, 240, dtype=np.int16)
        for enabled in (False, True):
            provider = object()
            service = SpeechService(provider, turns=TurnSettings("fixed"), half_duplex=enabled)
            service.open_room("room", Mock())
            with patch("perception.service.AsrStream") as stream:
                manager = service.turns["room"]
                await service("room", "mic", PcmChunk(pcm, 16000, 0, 0))
                manager.state = State.AGENT_SPEAKING
                await service("room", "mic", PcmChunk(pcm, 16000, 1600, 0))
                manager.state = State.LISTENING
                await service("room", "mic", PcmChunk(pcm, 16000, 3200, 0))
            chunks = [call.args[0] for call in stream.return_value.push.call_args_list]
            self.assertEqual([chunk.start_sample for chunk in chunks], [0, 1600, 3200])
            np.testing.assert_array_equal(chunks[1].samples, np.zeros_like(pcm) if enabled else pcm)
            np.testing.assert_array_equal(chunks[0].samples, chunks[2].samples)
            self.assertTrue(np.all(pcm == 240))


class TypedEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_routes_through_same_room_and_tool_without_asr(self):
        import asyncio
        from aiohttp.test_utils import TestClient, TestServer

        from perception.service import SpeechService
        from test_transport import CONFIG, HEADERS
        from transport.server import create_app
        from travel_intelligence.dialogue import LiveTravel

        class Session:
            response = None

            def __init__(self, config, metrics, name, identity, tone, settings, library, on_audio):
                self.name = name

            def emit(self, *args, **fields):
                pass

            async def connect(self):
                pass

            async def wait(self):
                await asyncio.Future()

            async def close(self):
                pass

        speech = SpeechService(turns=TurnSettings("fixed"), travel=LiveTravel())
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(CONFIG, session_factory=Session, speech=speech,
                             metrics_path=Path(directory)/"metrics.jsonl")
            async with TestClient(TestServer(app)) as client:
                async with client.post("/token", headers=HEADERS) as response:
                    self.assertEqual(response.status, 200)
                    room = (await response.json())["session"]
                speech.turns[room].attach("mic")
                endpoint = f"/text/{room}"
                for text in ("Find a flight from Pune tomorrow.", "Bhopal"):
                    async with client.post(endpoint, headers=HEADERS, json={"text": text}) as response:
                        self.assertEqual(response.status, 200)
                    task = speech.travel.tasks[room][1]
                    await asyncio.wait_for(task, 2)
                result = speech.snapshot(room)["travel"]
                self.assertEqual(result["tool_arguments"]["origin"], "iata:PNQ")
                self.assertEqual(result["tool_arguments"]["destination"], "iata:BHO")
                self.assertEqual(result["committed_transcript"], "Bhopal")
