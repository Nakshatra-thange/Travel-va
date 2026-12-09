import os
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
from livekit import api

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Config:
    url: str
    key: str = field(repr=False)
    secret: str = field(repr=False)

    @classmethod
    def load(cls, path=ROOT / ".env", environ=None):
        values = {**dotenv_values(path), **(os.environ if environ is None else environ)}
        names = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
        missing = [name for name in names if not (values.get(name) or "").strip()]
        if missing:
            raise ValueError("Missing configuration: " + ", ".join(missing))
        url, key, secret = (values[name].strip() for name in names)
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme == "wss"
                and re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", parsed.netloc)
                and parsed.port != 0 and parsed.path in ("", "/")
                and not parsed.query and not parsed.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("LIVEKIT_URL must be a secure LiveKit WebSocket origin")
        return cls(url, key, secret)

    def token(self, room, identity, *, publish=False):
        grants = api.VideoGrants(
            room_join=True,
            room=room,
            can_subscribe=True,
            can_publish=publish,
            can_publish_data=False,
            can_publish_sources=["microphone"] if publish else None,
        )
        return (
            api.AccessToken(self.key, self.secret)
            .with_identity(identity)
            .with_ttl(timedelta(minutes=5))
            .with_grants(grants)
            .to_jwt()
        )
