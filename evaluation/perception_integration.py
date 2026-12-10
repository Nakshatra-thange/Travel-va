"""Live Chrome, LiveKit and Sarvam integration using the public speech fixture."""

import argparse
import asyncio
import contextlib
import json
import logging
import os
import statistics
import subprocess
import tempfile
import wave
from collections import Counter
from pathlib import Path

import numpy as np
from aiohttp import ClientSession, web
from dotenv import dotenv_values

from evaluation.benchmark import fixtures
from perception.sarvam import SarvamProvider
from perception.service import SpeechService
from perception.vad import load_model
from transport import server
from transport.config import Config, ROOT


async def chrome_check(profile, origin, seconds, one_shot=False, finalize_on_disconnect=False, wait_for_asr=False, require_tone=True):
    devtools = Path(profile) / "DevToolsActivePort"
    for _ in range(100):
        if devtools.exists():
            break
        await asyncio.sleep(.1)
    port = devtools.read_text().splitlines()[0]
    async with ClientSession() as client:
        async with client.get(f"http://127.0.0.1:{port}/json/list") as response:
            page = next(tab for tab in await response.json() if tab["type"] == "page")
        async with client.ws_connect(page["webSocketDebuggerUrl"]) as ws:
            number = 0

            async def command(method, **params):
                nonlocal number
                number += 1
                await ws.send_json({"id": number, "method": method, "params": params})
                while True:
                    message = await ws.receive_json(timeout=10)
                    if message.get("id") == number:
                        assert "error" not in message
                        return message.get("result", {})

            async def js(expression):
                result = await command("Runtime.evaluate", expression=expression, awaitPromise=True,
                                       returnByValue=True, userGesture=True)
                assert "exceptionDetails" not in result, result.get("exceptionDetails")
                return result["result"].get("value")

            async def wait_for(expression, timeout=15):
                async with asyncio.timeout(timeout):
                    while not await js(expression):
                        await asyncio.sleep(.1)

            await command("Browser.setPermission", origin=origin,
                          permission={"name": "microphone"}, setting="granted")
            await command("Page.navigate", url=origin + "/")
            await wait_for("document.readyState === 'complete' && Boolean(window.LivekitClient)")
            await js(f"window.oneShot = {json.dumps(one_shot)}; window.waitForAsr = {json.dumps(wait_for_asr)}")
            await js("""(() => {
              Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                configurable: true, value: async () => {
                  const context = new AudioContext();
                  await context.resume();
                  const audio = await fetch('/__fixture.wav');
                  if (!audio.ok) throw new Error('Missing smoke fixture');
                  const buffer = await context.decodeAudioData(await audio.arrayBuffer());
                  const source = context.createBufferSource();
                  const destination = context.createMediaStreamDestination();
                  source.buffer = buffer;
                  source.loop = !window.oneShot;
                  source.connect(destination);
                  if (window.oneShot) {
                    // A quiet primer keeps the synthetic track clock running while the
                    // ASR session opens, before starting the matched speech fixture.
                    const primer = context.createConstantSource();
                    primer.offset.value = .000125;
                    primer.connect(destination);
                    primer.start();
                    const status = document.querySelector(window.waitForAsr ? '#transcript-status' : '#status');
                    const target = window.waitForAsr ? 'Listening' : 'Connected';
                    const observer = new MutationObserver(() => {
                      if (status.textContent === target) {
                        observer.disconnect();
                        source.start();
                      }
                    });
                    observer.observe(status, {childList: true});
                  } else source.start();
                  window.fixtureAudio = context;
                  return destination.stream;
                },
              });
              window.heard = false;
              window.hadPartial = false;
              window.readiness = [];
              for (const selector of ['#status', '#transcript-status']) {
                const element = document.querySelector(selector);
                new MutationObserver(() => window.readiness.push({
                  selector, state: element.textContent, time_ms: performance.now()
                })).observe(element, {childList: true});
              }
              document.addEventListener('playing', event => {
                  if (event.target.closest('#remote')) window.heard = true;
              }, true);
              const partial = document.querySelector('#transcript-partial');
              new MutationObserver(() => {
                  if (partial.textContent.trim()) window.hadPartial = true;
              }).observe(partial, {childList: true, characterData: true, subtree: true});
              document.querySelector('#aec').checked = false;
              document.querySelector('#ns').value = 'off';
              document.querySelector('#agc').checked = false;
              document.querySelector('#connect').click();
            })()""")
            await wait_for("document.querySelector('#status').textContent === 'Connected'", 20)
            if require_tone:
                await wait_for("window.heard", 10)
            try:
                await wait_for(
                    "window.hadPartial" if finalize_on_disconnect else
                    "window.hadPartial && document.querySelector('#transcript-final li') !== null", 25,
                )
            except TimeoutError as error:
                observed = await js("""({
                  status: document.querySelector('#transcript-status').textContent,
                  hidden: document.querySelector('#transcript').hidden, partial: window.hadPartial,
                  finals: document.querySelectorAll('#transcript-final li').length,
                  meter: document.querySelector('#level').value
                })""")
                raise AssertionError(f"Transcript display timed out: {observed}") from error
            await asyncio.sleep(seconds)
            if not one_shot:
                finals_before = await js("document.querySelectorAll('#transcript-final li').length")
                # Disconnect in a natural fixture silence interval after a completed utterance.
                await wait_for(f"document.querySelectorAll('#transcript-final li').length > {finals_before}", 12)
            before = await js("document.querySelectorAll('#transcript-final li').length")
            await js("document.querySelector('#disconnect').click()")
            await wait_for("document.querySelector('#status').textContent === 'Disconnected'")
            await wait_for("document.querySelector('#transcript-status').textContent === 'Transcription finished'", 17)
            result = await js("""({
              partial_seen: window.hadPartial, remote_playing: window.heard,
              readiness: window.readiness,
              finals_visible: document.querySelectorAll('#transcript-final li').length,
              raw: window.oneShot ? [...document.querySelectorAll('#transcript-final li')].map(e=>e.textContent).join(' ') : undefined,
              error: document.querySelector('#error').textContent
            })""")
            result["finals_before_disconnect"] = before
            assert result["finals_visible"] >= (1 if one_shot else 2) and not result["error"]
            return result


async def run(tmp, seconds, fixture_id=None, provider_name="sarvam", wait_for_asr=False, require_tone=True, asr_delay_ms=0):
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    if provider_name == "assemblyai":
        from perception.assemblyai import AssemblyAIProvider
        provider = AssemblyAIProvider(env.get("ASSEMBLYAI_API_KEY") or env.get("ASSEMBLY_API_KEY"))
    else:
        provider = SarvamProvider(env.get("SARVAM_API_KEY"))
    if asr_delay_ms:
        upstream = provider

        class DelayedProvider:
            @contextlib.asynccontextmanager
            async def connect(self):
                await asyncio.sleep(asr_delay_ms / 1000)
                async with upstream.connect() as connection:
                    yield connection

        provider = DelayedProvider()
    voice = SpeechService(provider, load_model())
    audio = Path(tmp) / "speech.wav"
    if fixture_id is None:
        speech = np.pad(fixtures()["clean"], (12000, 72000))
    else:
        import soxr
        from evaluation.asr_accuracy import AUDIO
        from evaluation.perception_benchmark import MANIFEST
        assert fixture_id in {case["id"] for case in json.loads(MANIFEST.read_text())}
        with wave.open(str(AUDIO / (fixture_id + ".wav"))) as source:
            pcm = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
            speech = np.pad(soxr.resample(pcm, source.getframerate(), 48000), (15360, 57600))
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(speech.astype("<i2", copy=False).tobytes())

    @web.middleware
    async def loopback(request, handler):
        if request.host != origin.removeprefix("http://"):
            raise web.HTTPForbidden()
        if request.method == "POST" and request.headers.get("Origin") != origin:
            raise web.HTTPForbidden()
        return await handler(request)

    server.local_only = loopback
    metrics_path = Path(tmp) / "runtime.jsonl"
    app = server.create_app(Config.load(), tone=require_tone, speech=voice, metrics_path=metrics_path)
    async def fixture_file(_request):
        return web.FileResponse(audio)

    app.router.add_get("/__fixture.wav", fixture_file)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
    profile = Path(tmp) / "chrome"
    chrome_args = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless",
        "--no-first-run", "--no-default-browser-check", "--use-fake-device-for-media-stream",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}", "about:blank",
    ]
    with subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as chrome:
        try:
            browser = await chrome_check(
                profile, origin, max(seconds, len(speech) / 48000) if provider_name == "assemblyai" else seconds,
                one_shot=fixture_id is not None, finalize_on_disconnect=provider_name == "assemblyai",
                wait_for_asr=wait_for_asr, require_tone=require_tone,
            )
        except Exception:
            rows = [json.loads(line) for line in metrics_path.read_text().splitlines()] if metrics_path.exists() else []
            print(json.dumps({"events": dict(Counter(r["event"] for r in rows)),
                              "errors": [(r["event"], r.get("reason") or r.get("error_type"))
                                         for r in rows if r["event"].endswith("_error")],
                              "max_rms": max((r["rms"] for r in rows if r["event"] == "audio_input_levels"), default=0)}))
            raise
        finally:
            chrome.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                chrome.wait(timeout=5)
            if chrome.poll() is None:
                chrome.kill()
            await runner.cleanup()

    rows = [json.loads(line) for line in metrics_path.read_text().splitlines()]
    events = Counter(row["event"] for row in rows)
    expected = ("browser_disconnected",) if fixture_id else ("speech_start", "speech_end", "browser_disconnected")
    if require_tone:
        expected += ("test_tone_sent",)
    assert all(events[name] >= 1 for name in expected)
    errors = [r for r in rows if r["event"].endswith("_error") or r["event"] in
              ("vad_queue_overflow", "metrics_dropped", "sample_discontinuity")]
    assert not errors, errors
    prep, = (r for r in rows if r["event"] == "preprocessing_end")
    vad, = (r for r in rows if r["event"] == "vad_track_end")
    asr, = (r for r in rows if r["event"] == "asr_audio_accounting")
    assert prep["output_samples"] == asr["input_samples"] == asr["locally_sent_samples"]
    assert vad["windows"] * 512 + vad["trailing_samples"] == asr["input_samples"]
    measures = ("first_partial_since_input_ms", "since_provider_speech_end_ms")
    first_speech = next((r["monotonic_ns"] for r in rows if r["event"] == "speech_start"), None)
    provider_ready = next((r["monotonic_ns"] for r in rows if r["event"] == "asr_connected"), None)
    onset_relative_ms = (first_speech - provider_ready) / 1e6 if first_speech and provider_ready else None
    return {
        "provider": provider_name, "fixture_id": fixture_id, "asr_delay_ms": asr_delay_ms,
        "wait_for_asr": wait_for_asr, "browser": browser, "speech_start_relative_to_asr_ready_ms": onset_relative_ms, "events": dict(events), "samples_16k": asr["input_samples"],
        "vad_windows": vad["windows"], "vad_queue_highwater": vad["queue_highwater"],
        "asr_queue_highwater": asr["queue_highwater"],
        "latency": {name: [r[name] for r in rows if name in r] for name in measures},
        "backend_connect_ms": [r["elapsed_ms"] for r in rows if r["event"] == "backend_connected"],
        "asr_connect_ms": [r["elapsed_ms"] for r in rows if r["event"] == "asr_connected"],
        "vad_live_p95_ms": statistics.quantiles(
            [r["inference_ms"] for r in rows if r["event"] == "vad_probability"], n=100)[94],
        "process": [{k: r[k] for k in ("cpu_percent", "peak_rss_bytes")} for r in rows if r["event"] == "process"],
        "billed_seconds": sum(r.get("billed_audio_seconds") or 0 for r in rows if r["event"] == "asr_session_end"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture-id")
    parser.add_argument("--provider", choices=("sarvam", "assemblyai"), default="sarvam")
    parser.add_argument("--wait-for-asr", action="store_true")
    parser.add_argument("--no-test-tone", action="store_true")
    parser.add_argument("--asr-delay-ms", type=int, default=0)
    options = parser.parse_args()
    logging.getLogger("livekit").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="voice-a-perception-") as temp:
        result = asyncio.run(asyncio.wait_for(run(temp, options.seconds, options.fixture_id, options.provider, options.wait_for_asr, not options.no_test_tone, options.asr_delay_ms), options.seconds + 70))
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
