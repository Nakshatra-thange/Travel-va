"""AssemblyAI 3.7 realtime agent adapter for the shared streaming interface."""

import asyncio
import json
import math
from contextlib import asynccontextmanager
from time import monotonic

from aiohttp import ClientError, ClientSession, WSServerHandshakeError, WSMsgType

from .asr import AsrError

ENDPOINT = "wss://streaming.assemblyai.com/v3/ws"
MODEL = "assemblyai-stt-3-7-realtime-agent"
BYTES_PER_SECOND = 32000
MIN_BYTES = 1600
MAX_BYTES = BYTES_PER_SECOND


def startup_error(data, close_code):
    # Keep arbitrary provider messages out of logs, while classifying common failures.
    message = " ".join(str(data.get(key, "")) for key in ("error", "message", "code")).casefold()
    if any(word in message for word in ("concurrent", "rate limit", "too many")):
        return AsrError("assembly_concurrency_429", retry=True)
    if any(word in message for word in ("credit", "quota", "billing", "payment")):
        return AsrError("assembly_quota")
    if any(word in message for word in ("unauthorized", "authentication", "api key")):
        return AsrError("assembly_auth")
    return AsrError(f"assembly_startup_close_{close_code}" if close_code is not None else "assembly_session_not_started",
                    retry=close_code in (None, 1006, 1011, 1012, 1013))


class AssemblyAIProvider:
    def __init__(self, key, endpoint=ENDPOINT, languages=("en", "hi"), keyterms=()):
        if not key:
            raise ValueError("ASSEMBLYAI_API_KEY is required for AssemblyAI ASR")
        self._key, self.endpoint = key, endpoint
        self.query = {"speech_model": MODEL, "sample_rate": "16000", "encoding": "pcm_s16le",
                      "language_detection": "true"}
        if languages:
            self.query["language_codes"] = json.dumps(list(languages))
        if keyterms:
            if len(keyterms) > 100 or any(not word or len(word) > 50 for word in keyterms):
                raise ValueError("AssemblyAI keyterm limits exceeded")
            self.query["keyterms_prompt"] = json.dumps(list(keyterms), ensure_ascii=False)

    @asynccontextmanager
    async def connect(self):
        async with ClientSession() as http:
            try:
                ws = await asyncio.wait_for(http.ws_connect(
                    self.endpoint, params=self.query, headers={"Authorization": self._key},
                    heartbeat=15, max_msg_size=128 * 1024,
                ), 8)
            except WSServerHandshakeError as error:
                raise AsrError(f"http_{error.status}", retry=error.status >= 500 or error.status == 429) from None
            except ClientError:
                raise AsrError("connection_failed", retry=True) from None
            async with ws:
                message = await ws.receive(timeout=5)
                data = message.json() if message.type is WSMsgType.TEXT else {}
                if data.get("type") != "Begin":
                    raise startup_error(data, ws.close_code)
                yield AssemblyAIConnection(ws)


def to_samples(value):
    if type(value) in (int, float) and 0 <= value < 86_400_000 and math.isfinite(value):
        return round(value * 16)
    return None


class AssemblyAIConnection:
    def __init__(self, ws):
        self.ws = ws
        self.tail = b""
        self.next_send = None
        self.pending_turn = False
        self.turn_finished = asyncio.Event()

    async def _paced_send(self, pcm):
        now = monotonic()
        if self.next_send is not None and self.next_send > now:
            await asyncio.sleep(self.next_send - now)
        await self.ws.send_bytes(pcm)
        # Respect the provider's real-time pacing even when startup buffered audio.
        self.next_send = max(self.next_send or now, now) + len(pcm) / BYTES_PER_SECOND

    async def send_audio(self, pcm):
        if len(pcm) % 2 or len(pcm) > MAX_BYTES:
            raise AsrError("assembly_invalid_pcm_packet")
        data = self.tail + pcm
        if len(data) > MAX_BYTES:
            await self._paced_send(data[:MAX_BYTES])
            data = data[MAX_BYTES:]
        if len(data) < MIN_BYTES:
            self.tail = data
        else:
            self.tail = b""
            await self._paced_send(data)

    async def end(self):
        if self.tail:
            await self._paced_send(self.tail.ljust(MIN_BYTES, b"\0"))
            self.tail = b""
        if self.next_send is not None and self.next_send > monotonic():
            await asyncio.sleep(max(0, self.next_send - monotonic()))
        if self.pending_turn:
            await self.ws.send_json({"type": "ForceEndpoint"})
            try:
                await asyncio.wait_for(self.turn_finished.wait(), 1.5)
            except TimeoutError:
                pass
        await self.ws.send_json({"type": "Terminate"})

    async def events(self):
        async for item in self.ws:
            if item.type is WSMsgType.ERROR:
                raise AsrError("assembly_socket_error", retry=True)
            if item.type is not WSMsgType.TEXT:
                continue
            data = item.json()
            kind = data.get("type")
            if kind == "SpeechStarted":
                yield {"kind": "speech_start"}
            elif kind == "Turn" and isinstance(data.get("transcript"), str):
                words = [word for word in data.get("words", []) if isinstance(word, dict)]
                turn = data.get("turn_order")
                if data.get("end_of_turn"):
                    self.pending_turn = False
                    self.turn_finished.set()
                elif data["transcript"].strip():
                    self.pending_turn = True
                    self.turn_finished.clear()
                yield {"kind": "final" if data.get("end_of_turn") else "partial", "text": data["transcript"],
                       "event_id": str(turn) if turn is not None else None, "language": data.get("language_code"),
                       "start_sample": to_samples(words[0].get("start")) if words else None,
                       "end_sample": to_samples(words[-1].get("end")) if words else None}
            elif kind == "Termination":
                yield {"kind": "end", "audio_seconds": data.get("audio_duration_seconds"),
                       "session_seconds": data.get("session_duration_seconds")}
                return
            elif kind in ("Error", "error") or "error" in data:
                raise startup_error(data, self.ws.close_code)
        if self.ws.close_code not in (1000, None):
            raise AsrError(f"assembly_socket_{self.ws.close_code}", retry=self.ws.close_code in (1006, 1011, 1012, 1013))
