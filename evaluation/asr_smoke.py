"""Exercise Saaras with the public speech fixture, paced as a live stream."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
from dotenv import dotenv_values

from evaluation.benchmark import fixtures
from perception.asr import AsrStream
from perception.sarvam import SarvamProvider
from perception.travel import keyterms
from transport.config import ROOT
from transport.pipeline import PcmChunk
from transport.resampling import StreamingResampler


async def run(pcm, provider):
    events, metrics = [], []
    stream = AsrStream(provider, events.append, lambda name, **data: metrics.append({"event": name, **data}))
    for start in range(0, pcm.size, 1600):
        stream.push(PcmChunk(pcm[start:start + 1600], 16000, start, 0))
        await asyncio.sleep(.1)
    await stream.close()
    return events, metrics


async def smoke(output, biased=False):
    import os

    key = os.environ.get("SARVAM_API_KEY") or dotenv_values(ROOT / ".env").get("SARVAM_API_KEY")
    if not key:
        raise SystemExit("SARVAM_API_KEY is missing")
    converter = StreamingResampler()
    speech = converter.process(fixtures()["clean"])
    pcm = np.concatenate((speech, converter.finish(), np.zeros(24000, np.int16)))
    events, metrics = await run(pcm, SarvamProvider(key, keyterms=keyterms() if biased else ()))
    report = {"model": "saaras:v4", "keyterms_enabled": biased, "input_samples": len(pcm),
              "events": [asdict(event) for event in events], "metrics": metrics}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    summary = {kind: sum(event.kind == kind for event in events) for kind in ("partial", "final", "error")}
    print(summary)
    if not summary["partial"] or not summary["final"] or summary["error"]:
        raise SystemExit("Saaras smoke failed; see the sanitized metrics report.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--travel-keyterms", action="store_true")
    args = parser.parse_args()
    asyncio.run(smoke(args.output, args.travel_keyterms))
