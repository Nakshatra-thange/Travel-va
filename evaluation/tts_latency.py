"""Opt-in matched Sarvam cold, preconnected and reused socket timing."""
import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
from time import monotonic

from dotenv import dotenv_values

from evaluation.turn_benchmark import percentiles
from voice_agent.providers import ProviderError, SarvamSynthesizer

PHRASES = (
    ("A simulated option from Pune Airport to Indira Gandhi International Airport.",
     "The fare is two thousand nine hundred nineteen Indian rupees for one passenger."),
    ("Where are you leaving from?",),
    ("A simulated train leaves Pune Junction at six forty five in the morning.",
     "There are three passengers."),
)


async def run(key):
    rows = []
    for parts in PHRASES:
        for mode in ("cold", "preconnected", "reused"):
            synth = SarvamSynthesizer(key)
            setup_ms = None
            try:
                begin = monotonic()
                if mode == "preconnected":
                    await synth.connection()
                    setup_ms = (monotonic()-begin)*1000
                if mode == "reused":
                    async with aclosing(synth.audio(parts, "en")) as warmup:
                        async for _ in warmup:
                            pass
                first = None
                total, chunks = 0, 0
                started = monotonic()
                async with aclosing(synth.audio(parts, "en")) as audio:
                    async for chunk in audio:
                        if first is None:
                            first = (monotonic()-started)*1000
                        total += len(chunk)
                        chunks += 1
                rows.append(dict(phrase=PHRASES.index(parts), mode=mode, first_audio_ms=first,
                                 complete_ms=(monotonic()-started)*1000, setup_ms=setup_ms,
                                 pcm_seconds=total/48000, chunks=chunks, reused=synth.connection_reused))
            except (ProviderError, TimeoutError) as error:
                rows.append(dict(mode=mode, error=str(error) if isinstance(error, ProviderError) else "timeout"))
                return dict(rows=rows, stopped_on_error=True)
            finally:
                await synth.close()
    return dict(rows=rows, first_audio_ms={mode: percentiles([row["first_audio_ms"] for row in rows if row["mode"] == mode])
                                          for mode in ("cold", "preconnected", "reused")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase7-tts.json"))
    args = parser.parse_args()
    result = asyncio.run(run(dotenv_values(".env")["SARVAM_API_KEY"]))
    args.output.write_text(json.dumps(result, indent=2)+"\n")
    raise SystemExit(result.get("stopped_on_error", False))
