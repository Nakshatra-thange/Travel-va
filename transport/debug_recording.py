"""Temporary, explicitly consented, local-only conversation evidence recording.

Nothing in this module reads process credentials or forwards audio/events over
the network. Recordings are written only to a caller-selected local directory.
Events are recursively scrubbed so accidental credential-shaped fields cannot
be persisted. Raw transcripts and audio *are* intentionally retained when the
user explicitly enables this diagnostic mode.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import threading
import time
import wave
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = ROOT / "debug_recordings"
CONSENT_FILE = ROOT / ".debug_recording"
STREAMS = (
    "browser_mic",
    "backend_received_pcm",
    "resampled_pcm",
    "asr_input_pcm",
    "agent_synthesized_audio",
)
SENSITIVE_KEY = re.compile(
    r"(?:api[_-]?key|key|token|secret|password|passwd|credential|authorization|auth|bearer|jwt|private[_-]?key)",
    re.I,
)
SENSITIVE_VALUE = re.compile(r"(?:api[_-]?key|bearer\s+\S+|jwt\s+\S+|-----BEGIN [A-Z ]+PRIVATE KEY-----)", re.I)


def scrub(value):
    """Remove credential-shaped fields recursively; preserve conversation evidence."""
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            name = str(key)
            if SENSITIVE_KEY.search(name):
                clean[name] = "[redacted]"
            else:
                clean[name] = scrub(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    if isinstance(value, str):
        return SENSITIVE_VALUE.sub("[redacted]", value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)


def safe_component(value):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value))[:120] or "session"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_consent_file(path=CONSENT_FILE):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def debug_recording_enabled():
    if os.environ.get("VOICE_DEBUG_RECORDING", "").casefold() in ("1", "true", "yes", "on"):
        return os.environ.get("VOICE_DEBUG_RECORDING_CONSENT", "").casefold() in ("1", "true", "yes", "on") or read_consent_file().get("consented") is True
    return read_consent_file().get("enabled") is True and read_consent_file().get("consented") is True


def debug_recording_consented():
    if os.environ.get("VOICE_DEBUG_RECORDING_CONSENT", "").casefold() in ("1", "true", "yes", "on"):
        return True
    return read_consent_file().get("consented") is True


class RoomDebug:
    """One synchronized, local-only session directory."""

    def __init__(self, root, room, *, consented=False):
        if not consented:
            raise ValueError("Explicit local debug-recording consent is required")
        self.room = room
        self.directory = Path(root) / f"{safe_component(room)}-{int(time.time()*1000)}"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.timeline_path = self.directory / "timeline.jsonl"
        self.streams = {}
        self.offsets = {}
        self.rates = {}
        self.lock = threading.RLock()
        self.closed = False
        consent = {
            "explicit_user_consent": True,
            "local_only": True,
            "credentials_logged": False,
            "created_utc": utc_now(),
            "room": room,
            "description": "Consented local microphone/audio/transcript/dialogue/tool debug recording.",
        }
        (self.directory / "consent.json").write_text(json.dumps(consent, indent=2) + "\n", encoding="utf-8")
        (self.directory / "README.txt").write_text(
            "Sensitive local debug recording. Contains raw audio/transcripts/tool arguments when emitted. "
            "No credentials are intentionally recorded. Delete this directory when finished.\n", encoding="utf-8")
        self.event("session_started", capture_streams=list(STREAMS))

    def event(self, name, **fields):
        with self.lock:
            if self.closed:
                return
            row = {
                "event": name,
                "room": self.room,
                "monotonic_ns": time.monotonic_ns(),
                "utc": utc_now(),
                **scrub(fields),
            }
            with self.timeline_path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

    def record_audio(self, stream, pcm, sample_rate, **fields):
        if stream not in STREAMS + ("other",):
            raise ValueError(f"Unknown debug audio stream: {stream}")
        if type(sample_rate) is not int or sample_rate <= 0:
            raise ValueError("Valid sample_rate is required")
        if isinstance(pcm, str):
            raise TypeError("PCM must be bytes")
        data = bytes(pcm)
        data = data[: len(data) // 2 * 2]
        with self.lock:
            if self.closed:
                return
            if stream not in self.streams:
                path = self.directory / f"{stream}.wav"
                output = wave.open(str(path), "wb")
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(sample_rate)
                self.streams[stream] = output
                self.offsets[stream] = 0
                self.rates[stream] = sample_rate
            if self.rates[stream] != sample_rate:
                self.event("capture_rate_changed", stream=stream, sample_rate=sample_rate)
                return
            offset = self.offsets[stream]
            num_frames = len(data) // 2
            if data:
                self.streams[stream].writeframesraw(data)
                self.offsets[stream] += num_frames
            self.event(
                "audio_chunk",
                stream=stream,
                sample_rate=sample_rate,
                encoding="pcm_s16le",
                channels=1,
                offset_frames=offset,
                num_frames=num_frames,
                **fields,
            )

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.event("session_closed", streams=sorted(self.streams), directory=str(self.directory))
            self.closed = True
            for output in self.streams.values():
                try:
                    output.close()
                except Exception:
                    pass
            self.streams.clear()


def open_room(root, room, *, consented=False):
    return RoomDebug(root or DEFAULT_ROOT, room, consented=consented)


def main():
    parser = argparse.ArgumentParser(description="Enable/disable temporary local debug recordings.")
    parser.add_argument("command", choices=("on", "off", "status"))
    parser.add_argument("--consent", action="store_true", help="Explicitly consent to local audio/transcript/tool debug recording")
    parser.add_argument("--directory", type=Path, default=DEFAULT_ROOT, help="Local recording directory")
    args = parser.parse_args()
    if args.command == "on":
        if not args.consent:
            parser.error("on requires --consent; recordings stay local but contain audio, transcripts and tool arguments")
        payload = {"enabled": True, "consented": True, "local_only": True, "created_utc": utc_now(), "directory": str(args.directory)}
        CONSENT_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        CONSENT_FILE.chmod(0o600)
        args.directory.mkdir(parents=True, exist_ok=True)
        print("Local debug recording ENABLED with explicit consent.")
        print(f"Recordings directory: {args.directory}")
        print("Run `python -m transport.debug_recording off` to disable. No credentials are recorded.")
    elif args.command == "off":
        try:
            CONSENT_FILE.unlink()
        except FileNotFoundError:
            pass
        os.environ.pop("VOICE_DEBUG_RECORDING", None)
        print("Local debug recording DISABLED. Existing recordings were not deleted.")
    else:
        print(json.dumps({"enabled": debug_recording_enabled(), "consented": debug_recording_consented(),
                          "flag_file": str(CONSENT_FILE), "directory": read_consent_file().get("directory", str(args.directory))}, indent=2))


if __name__ == "__main__":
    main()
