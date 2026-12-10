"""Provider comparisons for consented 16 kHz PCM or generated negative controls."""
import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import wave

from dotenv import dotenv_values
import numpy as np

from evaluation.asr_experiments import client_stream, direct_stream, rest
from perception.assemblyai import AssemblyAIProvider
from perception.sarvam import SarvamProvider
from perception.turns import TurnManager, TurnSettings
from perception.vad import Vad, load_model
from transport.config import ROOT
from transport.pipeline import PcmChunk


def read_pcm(path):
    with wave.open(str(path), "rb") as stream:
        if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Use 16 kHz mono PCM16, such as the session's asr_input_pcm.wav")
        if not 0 < stream.getnframes() <= 16000 * 90:
            raise ValueError("Use a focused recording of at most 90 seconds")
        return np.frombuffer(stream.readframes(stream.getnframes()), "<i2")


def gate(pcm, windows):
    """Keep 320 ms of pre-roll and 800 ms of trailing audio in offline replay."""
    result = np.zeros_like(pcm)
    for window in windows:
        if window.speech:
            start, end = max(0, window.start_sample-5120), window.end_sample+12800
            result[start:end] = pcm[start:end]
    return result


async def inspect(pcm, model, providers):
    windows = Vad(model, threshold=.35).push(PcmChunk(pcm, 16000, 0, 0))
    committed = []
    manager = TurnManager("offline-control", TurnSettings("fixed", recover_transcript=True),
                          lambda *args, **kwargs: None, committed.append)
    manager.attach("fixture")
    for window in windows:
        manager.observe("fixture", window)
    observations = {
        "audio_samples": len(pcm),
        "vad_positive_windows": sum(row.speech for row in windows),
        "vad_peak": max((row.value for row in windows), default=None),
        "local_manager_commits_without_provider_text": len(committed),
        "comparisons": {},
    }
    billing_failure = False
    for name, execute, provider, use_gate in providers:
        data = gate(pcm, windows) if use_gate else pcm
        if billing_failure and name.startswith("sarvam"):
            observations["comparisons"][name] = {"status": "skipped_after_sarvam_402"}
            continue
        row = {"input_pcm_sha256": sha256(data.tobytes()).hexdigest()}
        try:
            async with asyncio.timeout(len(data)/16000+22):
                transcript, metrics = await (execute(data, provider) if execute == rest
                                             else execute(data, provider, 100))
            errors = [m.get("reason") for m in metrics if m["event"] in ("asr_error", "asr_connection_error")]
            row.update(transcript=transcript, metrics=metrics, status="provider_error" if errors else "complete")
            billing_failure |= any(reason and "402" in reason for reason in errors) and name.startswith("sarvam")
        except Exception as error:
            # Provider exceptions may embed connection details. Store only type and known status.
            message = str(error)
            billing_failure |= "402" in message and name.startswith("sarvam")
            row.update(status="provider_402" if billing_failure and name.startswith("sarvam") else type(error).__name__)
        observations["comparisons"][name] = row
    return observations, billing_failure


async def main(args):
    if args.audio and not args.consent_provider_upload:
        raise SystemExit("Recorded audio requires --consent-provider-upload before paid-provider comparison")
    config = dotenv_values(ROOT / ".env")
    sarvam = SarvamProvider(config["SARVAM_API_KEY"])
    providers = [
        ("sarvam_application", client_stream, sarvam, False),
        ("sarvam_vad_gated", client_stream, sarvam, True),
    ]
    if args.audio:
        providers += [("sarvam_direct", direct_stream, sarvam, False), ("sarvam_batch", rest, sarvam, False)]
        assembly = config.get("ASSEMBLYAI_API_KEY") or config.get("ASSEMBLY_API_KEY")
        if assembly:
            providers.append(("assemblyai_realtime", client_stream, AssemblyAIProvider(assembly), False))
        inputs = {"consented_capture": read_pcm(args.audio)}
    else:
        rng = np.random.default_rng(90210)
        inputs = {"digital_silence": np.zeros(48000, np.int16),
                  "synthetic_background_noise": rng.normal(0, 140, 48000).astype(np.int16)}
    artifact = {}
    model = load_model()
    for label, pcm in inputs.items():
        row, billing_failure = await inspect(pcm, model, providers)
        artifact[label] = row
        if billing_failure:
            providers = [item for item in providers if not item[0].startswith("sarvam")]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Refuse to overwrite evidence from a previous comparison.
    with open(args.output, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as handle:
        json.dump(artifact, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print({label: {name: row["status"] for name, row in data["comparisons"].items()}
           for label, data in artifact.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", type=Path)
    parser.add_argument("--consent-provider-upload", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
