"""Opt-in Chrome and LiveKit Cloud verification with synthetic microphone fixtures."""

import argparse
import asyncio
from collections import Counter
import contextlib
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import wave

from aiohttp import ClientSession, web
from dotenv import dotenv_values
import numpy as np
import soxr

from perception.sarvam import SarvamProvider
from perception.service import SpeechService
from perception.turns import TurnSettings
from perception.vad import load_model
from transport.config import Config, ROOT
from transport import server
from travel_intelligence.dialogue import LiveTravel
from voice_agent.orchestrator import VoiceAgent
from voice_agent.providers import OpenRouterPlanner, SarvamSynthesizer

FLIGHT = "Find flights from Pune Airport to Delhi Airport tomorrow."
REPAIR = "Actually, three passengers please."
SCENARIOS = {
    "english-flight": (("en-in", FLIGHT),),
    "hindi-flight": (("hinglish", "मुझे flights from Pune Airport to Delhi Airport tomorrow चाहिए।"),),
    "missing-origin": (("en-in", "Find flights to Delhi Airport tomorrow."),),
    "correction": (("en-in", FLIGHT), ("en-in", REPAIR)),
    "barge-in": (("en-in", FLIGHT), ("en-in", REPAIR)),
    "general-llm": (("en-in", "What is the baggage allowance?"),),
}


class DevTools:
    def __init__(self, socket):
        self.socket = socket
        self.id = 0

    async def call(self, method, **params):
        self.id += 1
        await self.socket.send_json(dict(id=self.id, method=method, params=params))
        while True:
            reply = await self.socket.receive_json(timeout=12)
            if reply.get("id") == self.id:
                if "error" in reply:
                    raise AssertionError(f"CDP {method} failed")
                return reply.get("result", {})

    async def js(self, expression):
        reply = await self.call("Runtime.evaluate", expression=expression, awaitPromise=True,
                                returnByValue=True, userGesture=True)
        if "exceptionDetails" in reply:
            raise AssertionError("Browser JS evaluation failed")
        return reply["result"].get("value")

    async def wait(self, expression, seconds=22):
        async with asyncio.timeout(seconds):
            while not await self.js(expression):
                await asyncio.sleep(.08)


INJECT = """
(() => {
  const baseFetch = window.fetch;
  window.test = { room: null, decoded: [], injections: [], turns: {}, travel: {}, progress: [], recognition: [] };
  const seen = new Set();
  window.fetch = async (...args) => {
    const response = await baseFetch(...args);
    if (String(args[0]).startsWith('/token') && response.ok) {
      const {session} = await response.clone().json();
      window.test.room = session;
    }
    if (String(args[0]).startsWith('/transcripts/') && response.ok) {
      const feed = await response.clone().json();
      for (const event of [...feed.finals, feed.partial].filter(Boolean)) {
        const key = JSON.stringify(event);
        if (seen.has(key) || seen.size >= 512) continue;
        seen.add(key);
        window.test.recognition.push({ observed_ms: performance.now(), ...event });
      }
    }
    return response;
  };
  const destinationState = {};
  Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
    configurable: true,
    value: async () => {
      const context = new AudioContext();
      await context.resume();
      const dest = context.createMediaStreamDestination();
      const primer = context.createConstantSource();
      primer.offset.value = .000125;
      primer.connect(dest);
      primer.start();
      destinationState.context = context;
      destinationState.dest = dest;
      return dest.stream;
    },
  });
  window.testPlay = async index => {
    const {context, dest} = destinationState;
    const response = await baseFetch('/__voice_fixture/' + index);
    if (!response.ok) throw new Error('audio missing');
    const buffer = await context.decodeAudioData(await response.arrayBuffer());
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(dest);
    const started = performance.now() + 25;
    window.test.injections.push({started, duration_ms: buffer.duration * 1000});
    source.start(context.currentTime + .025);
  };
  const ears = new Set();
  document.addEventListener('playing', event => {
    const element = event.target;
    if (!element.closest('#remote') || !element.srcObject || ears.has(element.srcObject.id)) return;
    ears.add(element.srcObject.id);
    const context = destinationState.context;
    const stream = element.srcObject;
    const node = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    const quiet = context.createGain();
    quiet.gain.value = 0;
    analyser.fftSize = 512;
    node.connect(analyser).connect(quiet).connect(context.destination);
    const block = new Float32Array(analyser.fftSize);
    const result = {first_ms: null, last_ms: null, max_rms: 0};
    window.test.decoded.push(result);
    const tick = setInterval(() => {
      analyser.getFloatTimeDomainData(block);
      const rms = Math.sqrt(block.reduce((sum, value) => sum + value * value, 0) / block.length);
      result.max_rms = Math.max(result.max_rms, rms);
      if (rms > .006) {
        result.first_ms ??= performance.now();
        result.last_ms = performance.now();
      }
      if (!element.isConnected || stream.getAudioTracks().every(track => track.readyState === 'ended')) {
        clearInterval(tick);
        node.disconnect();
        analyser.disconnect();
        quiet.disconnect();
      }
    }, 20);
  }, true);
  const travelPanel = document.querySelector('#travel-diagnostics');
  new MutationObserver(() => {
    if (travelPanel.textContent) {
      const data = JSON.parse(travelPanel.textContent);
      window.test.travel[data.turn_id] = data;
    }
  }).observe(travelPanel, {childList: true});
  const history = document.querySelector('#agent-history');
  new MutationObserver(() => {
    window.test.progress = Array.from(history.children).map(el => el.textContent);
    window.test.responses = Array.from(history.children).map(el => el.lastElementChild?.textContent);
  }).observe(history, {childList: true});
  document.querySelector('#aec').checked = false;
  document.querySelector('#ns').value = 'off';
  document.querySelector('#agc').checked = false;
  document.querySelector('#connect').click();
})()
"""


async def write_fixture(directory, case, index, voice, text, key):
    if voice in ("hi", "hinglish"):
        synth = SarvamSynthesizer(key)
        try:
            audio = b"".join([block async for block in synth.audio((text,), voice)])
        finally:
            await synth.close()
        pcm = soxr.resample(np.frombuffer(audio, "<i2"), synth.sample_rate, 48000)
    else:
        raw = directory / f"{case}-{index}-raw.wav"
        subprocess.run(["espeak-ng", "-v", voice, "-w", str(raw), text], check=True)
        with wave.open(str(raw)) as source:
            pcm = np.frombuffer(source.readframes(source.getnframes()), "<i2")
            pcm = soxr.resample(pcm, source.getframerate(), 48000)
    energetic = np.flatnonzero(np.abs(pcm.astype(np.int32)) > 200)
    pcm = np.pad(pcm, (12000, 0))
    path = directory / f"{case}-{index}.wav"
    with wave.open(str(path), "wb") as destination:
        destination.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        destination.writeframes(pcm.astype("<i2", copy=False).tobytes())
    return path, (int(energetic[-1]) + 12000) / 48


def check(case, browser, rows, fixture_ends):
    travel = browser["travel"]
    counters = Counter(row["event"] for row in rows)
    assert browser["decoded"][0]["max_rms"] > .006
    assert counters["voice_first_frame_accepted"] >= 1
    assert counters["turn_committed"] == len(SCENARIOS[case])
    first = travel["1"]
    if case == "missing-origin":
        assert first["clarification"]["slot"] == "origin" and first["tool_arguments"] is None
    elif case == "general-llm":
        assert counters["voice_llm_complete"] == 1 and first["effective_intent"] == "general_travel_query"
    else:
        args = first["tool_arguments"]
        assert args and args["origin"] == "iata:PNQ" and args["destination"] == "iata:DEL"
        assert first["tool_result"]["offers"] and first["tool_result"]["simulated"]
        if case == "hindi-flight":
            assert any(row.get("language") in ("hi", "hinglish") for row in rows if row["event"] == "voice_text_ready")
    if case in ("correction", "barge-in"):
        args, updated = first["tool_arguments"], travel["2"]["tool_arguments"]
        assert updated and updated["passengers"] == 3
        assert all(args[key] == updated[key] for key in ("origin", "destination", "travel_date"))
        assert len(browser["decoded"]) >= 2 and browser["decoded"][1]["max_rms"] > .006
    if case == "barge-in":
        cancel, = [row for row in rows if row["event"] == "turn_playback_cancelled"]
        retired, = [row for row in rows if row["event"] == "voice_response_retired"
                    and row["generation_id"] == cancel["generation_id"]]
        assert retired["status"] == "interrupted" and retired["frame_count"] == cancel["frames_submitted"]
        assert cancel["last_voice_submit_relative_ms"] <= 0
    retired = [row["status"] for row in rows if row["event"] == "voice_response_retired"]
    expected = ["interrupted", "complete"] if case == "barge-in" else ["complete"] * len(SCENARIOS[case])
    assert retired == expected
    events = timing_events(rows)
    return dict(pass_checks=True, fixture_source="Bulbul v4 Flash" if case == "hindi-flight" else "eSpeak NG", browser_pcm=browser["decoded"], injected=browser["injections"],
                fixture_speech_end_ms=fixture_ends, events=events,
                responses=[dict(turn=int(key), transcript=value["committed_transcript"],
                                clarification=value["clarification"], tool_arguments=value["tool_arguments"],
                                offers=len((value["tool_result"] or {}).get("offers", [])))
                           for key, value in travel.items()],
                visible_conversation=browser["progress"])


def timing_events(rows):
    if not rows:
        return []
    names = ("turn_decision", "turn_committed", "asr_transcript", "voice_response_started", "voice_text_ready",
             "voice_llm_complete", "voice_tts_request", "voice_tts_first_audio", "voice_tts_chunk",
             "voice_tts_complete", "voice_track_published", "voice_first_frame_accepted",
             "voice_local_playout_drained", "voice_response_retired", "turn_interrupted",
             "turn_playback_cancelled", "asr_session_end", "asr_audio_send", "asr_provider_speech_end",
             "asr_finalize_request", "turn_stable_partial", "turn_vad_speech_end",
             "travel_speculation_issued", "travel_speculation_outcome", "voice_llm_request", "turn_transcript_late", "speech_end", "voice_response_error", "voice_tts_preconnected", "voice_tts_preconnect_failed", "asr_audio_accounting", "vad_track_end", "worker_wait")
    anchor = rows[0]["monotonic_ns"]
    return [{k: v for k, v in row.items() if k not in ("room", "utc", "monotonic_ns", "track_sid", "travel_stage_clock_ns")}
              | {"room_clock_ms": (row["monotonic_ns"]-anchor)/1e6}
              | ({"travel_stage_room_clock_ms": {k:(v-anchor)/1e6 for k,v in row["travel_stage_clock_ns"].items()}}
                 if "travel_stage_clock_ns" in row else {})
              for row in rows if row["event"] in names and (
                  row["event"] != "asr_transcript" or row.get("kind") == "final")]


async def run(directory, cases, silence_ms=None, speculate=False, turn_timeout_ms=1800, preconnect_tts=False,
              *, scripts=None, interruptions=None, assess=None, recover_transcript=False):
    scripts = SCENARIOS if scripts is None else scripts
    interruptions = {"barge-in"} if interruptions is None else interruptions
    env = {**dotenv_values(ROOT/".env"), **os.environ}
    asr = SarvamProvider(env["SARVAM_API_KEY"], silence_duration_ms=silence_ms)
    planner = OpenRouterPlanner(env["OPENROUTER_API_KEY"]) if env.get("OPENROUTER_API_KEY") else None
    speech = SpeechService(asr, load_model(), turns=TurnSettings("fixed", 600, timeout_ms=turn_timeout_ms, recover_transcript=recover_transcript or assess is not None), travel=LiveTravel(speculate=speculate))
    metrics_path = directory / "metrics.jsonl"

    @web.middleware
    async def loopback(request, handler):
        if request.host != origin.removeprefix("http://"):
            raise web.HTTPForbidden()
        if request.method == "POST" and request.headers.get("Origin") != origin:
            raise web.HTTPForbidden()
        return await handler(request)

    original_middleware = server.local_only
    server.local_only = loopback
    try:
        app = server.create_app(Config.load(), speech=speech, metrics_path=metrics_path, preconnect_tts=preconnect_tts,
                                voice_factory=lambda registry: VoiceAgent(registry, SarvamSynthesizer(env["SARVAM_API_KEY"]), planner))
    finally:
        server.local_only = original_middleware
    clips = []
    ends = []
    for case in cases:
        fixtures = [await write_fixture(directory, case, i, *script, env["SARVAM_API_KEY"])
                    for i, script in enumerate(scripts[case])]
        clips.append([path for path, _ in fixtures])
        ends.append([end for _, end in fixtures])
    case_index = 0

    async def fixture(request):
        return web.FileResponse(clips[case_index][int(request.match_info["index"])])

    app.router.add_get("/__voice_fixture/{index}", fixture)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
    profile = directory / "chrome"
    args = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "--headless", "--no-first-run", "--no-default-browser-check", "--disable-background-timer-throttling",
            "--use-fake-device-for-media-stream", "--remote-debugging-port=0", f"--user-data-dir={profile}",
            "about:blank"]
    observed = []
    with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as chrome:
        try:
            devtools = profile / "DevToolsActivePort"
            async with asyncio.timeout(8):
                while not devtools.exists():
                    await asyncio.sleep(.1)
            port = devtools.read_text().splitlines()[0]
            async with ClientSession() as client:
                async with client.get(f"http://127.0.0.1:{port}/json/list") as response:
                    tab = next(tab for tab in await response.json() if tab["type"] == "page")
                async with client.ws_connect(tab["webSocketDebuggerUrl"]) as socket:
                    cdp = DevTools(socket)
                    await cdp.call("Browser.setPermission", origin=origin, permission={"name": "microphone"}, setting="granted")
                    for case_index, case in enumerate(cases):
                        fail = None
                        await cdp.call("Page.navigate", url=origin + "/")
                        await cdp.wait("document.readyState === 'complete' && Boolean(window.LivekitClient)", 12)
                        await cdp.js(INJECT)
                        try:
                            await cdp.wait("document.querySelector('#transcript-status').textContent === 'Listening'", 20)
                            await cdp.js("window.testPlay(0)")
                            await cdp.wait("window.test.decoded.some(sample => sample.first_ms !== null)")
                            for index in range(1, len(scripts[case])):
                                if case not in interruptions:
                                    await cdp.wait("document.querySelector('#agent-state').textContent === 'Listening'", 55)
                                await cdp.js(f"window.testPlay({index})")
                                await cdp.wait(f"window.test.decoded.filter(sample => sample.first_ms !== null).length >= {index+1}", 28)
                            await cdp.wait("document.querySelector('#agent-state').textContent === 'Listening'", 55 if assess else 30)
                        except (TimeoutError, AssertionError) as error:
                            fail = type(error).__name__
                        browser = await cdp.js("window.test")
                        await cdp.js("document.querySelector('#disconnect').click()")
                        try:
                            await cdp.wait("document.querySelector('#status').textContent === 'Disconnected'", 5)
                        except TimeoutError:
                            fail = fail or "disconnect_timeout"
                        observed.append((case, browser, fail))
                        print(case, fail or "observed", browser["progress"], flush=True)
        finally:
            chrome.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                chrome.wait(timeout=4)
            if chrome.poll() is None:
                chrome.kill()
            await runner.cleanup()
    rows = [json.loads(line) for line in metrics_path.read_text().splitlines()]
    out = {}
    for i, (case, browser, fail) in enumerate(observed):
        matches = [row for row in rows if row["room"] == browser["room"]]
        if assess:
            out[case] = assess(case, browser, matches, ends[i], fail)
            continue
        if not fail:
            try:
                out[case] = check(case, browser, matches, ends[i])
                continue
            except (AssertionError, KeyError, ValueError, IndexError) as error:
                fail = type(error).__name__
        out[case] = dict(pass_checks=False, failure=fail, visible_conversation=browser["progress"],
                         browser_pcm=browser["decoded"],
                         events=timing_events(matches), event_counts=dict(Counter(row["event"] for row in matches)),
                         fixture_speech_end_ms=ends[i], injected=browser["injections"],
                         errors=[{k: row[k] for k in ("event","reason","error_type") if k in row}
                                 for row in matches if row["event"].endswith("_error")])
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=tuple(SCENARIOS))
    parser.add_argument("--asr-vad-ms", type=int, choices=(800, 1000))
    parser.add_argument("--speculate-search", action="store_true")
    parser.add_argument("--turn-timeout-ms", type=int, default=1800)
    parser.add_argument("--preconnect-tts", action="store_true")
    parser.add_argument("--recover-transcript", action="store_true", help="Apply the final travel demo recovery policy")
    parser.add_argument("--output", type=Path, default=Path("evaluation/results/phase6-cloud.json"))
    args = parser.parse_args()
    logging.getLogger("livekit").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="voice-a-agent-") as temp:
        result = asyncio.run(run(Path(temp), args.case or list(SCENARIOS), args.asr_vad_ms, args.speculate_search,
                                 args.turn_timeout_ms, args.preconnect_tts, recover_transcript=args.recover_transcript))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    raise SystemExit(any(not row["pass_checks"] for row in result.values()))
