"""Saaras v4 realtime API adapter using the existing aiohttp dependency."""

import asyncio
import base64
import json
import math
from contextlib import asynccontextmanager

from aiohttp import ClientError, ClientSession, WSServerHandshakeError, WSMsgType

from .asr import AsrError

ENDPOINT = "wss://api.sarvam.ai/speech-to-text-realtime/ws"


class SarvamProvider:
    def __init__(self, key, language="auto", mode="codemix", keyterms=(), endpoint=ENDPOINT, stream_type="fast",
                 silence_duration_ms=None):
        if not key:
            raise ValueError("SARVAM_API_KEY is required for Sarvam ASR")
        if mode not in ("codemix", "transcribe", "translit", "verbatim"):
            raise ValueError("Unsupported Sarvam transcript mode")
        if stream_type not in ("fast", "balanced"):
            raise ValueError("Unsupported Sarvam partial stream type")
        self.key, self.endpoint = key, endpoint
        self.query = {
            "model": "saaras:v4", "language_code": language, "mode": mode,
            "stream_type": stream_type, "sample_rate": "16000", "encoding": "linear16",
            "return_timestamps": "true", "endpointing": "vad",
        }
        if silence_duration_ms is not None:
            if silence_duration_ms not in (800, 1000):
                raise ValueError("Experimental Sarvam silence must be 800 or 1000 ms")
            self.query["silence_duration_ms"] = silence_duration_ms
        if keyterms:
            if len(keyterms) > 50 or any(not term or len(term) > 64 for term in keyterms):
                raise ValueError("Invalid Sarvam keyterms")
            self.query["keyterms"] = json.dumps(list(keyterms), ensure_ascii=False)

    @asynccontextmanager
    async def connect(self):
        async with ClientSession() as http:
            try:
                socket = await asyncio.wait_for(http.ws_connect(
                    self.endpoint, params=self.query, headers={"api-subscription-key": self.key},
                    heartbeat=15, max_msg_size=64 * 1024,
                ), 8)
            except WSServerHandshakeError as error:
                raise AsrError(f"http_{error.status}", retry=error.status >= 500 or error.status == 429) from None
            except ClientError:
                raise AsrError("connection_failed", retry=True) from None
            async with socket:
                yield SarvamConnection(socket)


def samples(seconds):
    if type(seconds) in (int, float) and 0 <= seconds < 86400 and math.isfinite(seconds):
        return round(seconds * 16000)
    return None


class SarvamConnection:
    def __init__(self, socket):
        self.socket = socket

    async def send_audio(self, pcm):
        await self.socket.send_json({"event": "audio_input", "audio": base64.b64encode(pcm).decode("ascii")})

    async def end(self):
        await self.socket.send_json({"event": "end"})

    async def events(self):
        async for item in self.socket:
            if item.type is WSMsgType.ERROR:
                raise AsrError("socket_error", retry=True)
            if item.type is not WSMsgType.TEXT:
                continue
            data = item.json()
            name = data.get("event")
            if name in ("transcript.partial", "transcript.final") and isinstance(data.get("text"), str):
                yield {
                    "kind": name.split(".")[1], "text": data["text"], "language": data.get("language"),
                    "start_sample": samples(data.get("start_s")), "end_sample": samples(data.get("end_s")),
                    "event_id": data.get("utterance_id") or data.get("segment_id"),
                    "confidence": data.get("confidence"),
                }
            elif name in ("vad.speech_start", "vad.speech_end"):
                yield {"kind": name.split(".")[1]}
            elif name == "session.end":
                yield {"kind": "end", "audio_seconds": data.get("audio_duration_s")}
                return
            elif name == "error":
                # Provider details can contain user data. Report only the status.
                status = data.get("status_code")
                reason = f"provider_{status}" if isinstance(status, int) else "provider_error"
                raise AsrError(reason, retry=isinstance(status, int) and (status >= 500 or status in (408, 429)))
        close = self.socket.close_code
        if close not in (1000, None):
            raise AsrError(f"socket_{close}", retry=close not in (1003, 4000))
