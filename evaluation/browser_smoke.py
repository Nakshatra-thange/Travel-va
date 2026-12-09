"""LiveKit Cloud integration using an isolated macOS Chrome synthetic microphone."""

import argparse
import asyncio
from collections import Counter
import contextlib
import json
import logging
from pathlib import Path
import statistics
import subprocess
import tempfile

from aiohttp import ClientSession, web
from transport.config import Config
from transport import server
from transport.preprocessing import RNNOISE_PATH
from .benchmark import CONFIGURATIONS

logging.getLogger("livekit").setLevel(logging.CRITICAL)

async def chrome_check(profile, origin, configurations):
    endpoint = Path(profile) / "DevToolsActivePort"
    for _ in range(100):
        if endpoint.exists():
            break
        await asyncio.sleep(.1)
    port = endpoint.read_text().splitlines()[0]
    async with ClientSession() as http:
        async with http.get(f"http://127.0.0.1:{port}/json/list") as response:
            page = next(x for x in await response.json() if x["type"] == "page")
        async with http.ws_connect(page["webSocketDebuggerUrl"]) as ws:
            seq = 0
            async def command(method, **params):
                nonlocal seq
                seq += 1
                await ws.send_json({"id": seq, "method": method, "params": params})
                while True:
                    message = await ws.receive_json(timeout=10)
                    if message.get("id") == seq:
                        assert "error" not in message, message.get("error")
                        return message.get("result", {})
            async def evaluate(expression):
                value = await command("Runtime.evaluate", expression=expression,
                                      awaitPromise=True, returnByValue=True, userGesture=True)
                assert "exceptionDetails" not in value
                return value["result"].get("value")
            async def until(expression, seconds=10):
                for _ in range(seconds * 10):
                    if await evaluate(expression):
                        return True
                    await asyncio.sleep(.1)
                return False
            await command("Browser.setPermission", origin=origin,
                          permission={"name": "microphone"}, setting="granted")
            await command("Page.navigate", url=origin + "/")
            assert await until("document.readyState === 'complete' && Boolean(document.querySelector('#ns') && window.LivekitClient)")
            assert await evaluate("document.querySelector('#aec').checked && document.querySelector('#agc').checked")
            await evaluate("document.addEventListener('playing', e => { if(e.target.closest('#remote')) window.remotePlaying = true }, true)")
            await evaluate("""(() => {
              const proto = window.LivekitClient.Room.prototype;
              const on = proto.on;
              proto.on = function (...args) {
                if (args[0] === window.LivekitClient.RoomEvent.TrackSubscribed) window.smokeRoom = this;
                return on.apply(this, args);
              };
            })()""")
            results = {}
            for key, settings in configurations.items():
                await evaluate(f"""
                    window.remotePlaying=false;
                    document.querySelector('#aec').checked={json.dumps(settings.echo_cancellation)};
                    document.querySelector('#agc').checked={json.dumps(settings.auto_gain_control)};
                    document.querySelector('#ns').value={json.dumps(settings.noise_mode)};
                    document.querySelector('#connect').click();
                """)
                connected = await until("document.querySelector('#status').textContent === 'Connected'", 20)
                assert connected, await evaluate("document.querySelector('#error').textContent")
                assert await evaluate("document.querySelector('#ns').matches(':disabled')")
                assert await until("window.remotePlaying", 8), f"{key}: remote HTML audio did not start"
                await asyncio.sleep(13)
                data = await evaluate("JSON.parse(document.querySelector('#diagnostics').textContent)")
                capture = data["capture"]
                assert capture["noise_mode"] == settings.noise_mode
                for name, expected in (
                    ("noise_suppression", settings.noise_mode == "webrtc"),
                    ("echo_cancellation", settings.echo_cancellation),
                    ("auto_gain_control", settings.auto_gain_control),
                ):
                    assert capture[name] is expected and capture[name + "_requested"] is expected
                assert capture["backend_output_sample_rate"] == 16000
                if key != "D":
                    assert (capture["sample_rate"], capture["channels"]) == (48000, 1), capture
                else:
                    # With browser processing bypassed, Chromium can expose native device format.
                    # The same 48 kHz mono PCM assertion applies to every server-side run below.
                    assert capture["sample_rate"] in (44100, 48000) and capture["channels"] in (1, 2), capture
                assert data["webrtc"]["codec"] == "audio/opus" and data["webrtc"]["packets_sent"] > 0
                reconnected = False
                if key == "D":
                    await evaluate("""(() => {
                      window.smokeRoom.once(window.LivekitClient.RoomEvent.Reconnected,
                        () => { window.signalResumed = true; });
                      window.smokeRoom.simulateScenario('signal-reconnect').catch(() => {});
                    })()""")
                    assert await until("window.signalResumed", 15), "SDK signaling recovery timed out"
                    await asyncio.sleep(5)
                    reconnected = True
                if key == "C":
                    # Short sustained session for native state, bounded handoff and RSS observations.
                    await asyncio.sleep(52)
                await evaluate("document.querySelector('#mute').click()")
                assert await until("document.querySelector('#mute').textContent === 'Unmute' && document.querySelector('#level').value === 0")
                await evaluate("document.querySelector('#mute').click()")
                assert await until("document.querySelector('#mute').textContent === 'Mute' && document.querySelector('#level').value > 0")
                await evaluate("document.querySelector('#disconnect').click()")
                assert await until("document.querySelector('#status').textContent === 'Disconnected' && !document.querySelector('#agc').matches(':disabled')")
                results[key] = {"diagnostics": data, "remote_playback": True, "mute_unmute": True,
                                "sdk_signaling_reconnect": reconnected}
                print(f"{key}: browser assertions passed", flush=True)
            return results

async def main(tmp, output, selected):
    @web.middleware
    async def test_loopback(request, handler):
        if request.host != origin.removeprefix("http://"):
            raise web.HTTPForbidden()
        if request.method == "POST" and request.headers.get("Origin") != origin:
            raise web.HTTPForbidden()
        return await handler(request)

    server.local_only = test_loopback
    configurations = {key: settings for key, settings in CONFIGURATIONS.items()
                      if key in selected and (key != "C" or RNNOISE_PATH.is_file())}
    metrics = Path(tmp) / "transport.jsonl"
    cursors = {}
    async def on_audio(room, track, chunk):
        key = room, track
        assert chunk.sample_rate == 16000 and chunk.start_sample == cursors.get(key, 0)
        cursors[key] = chunk.start_sample + chunk.samples.size
    runner = web.AppRunner(server.create_app(Config.load(), tone=True, metrics_path=metrics, on_audio=on_audio), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
    profile = str(Path(tmp) / "chrome")
    with subprocess.Popen(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                           "--headless", "--no-first-run", "--no-default-browser-check",
                           "--use-fake-device-for-media-stream", "--remote-debugging-port=0",
                           f"--user-data-dir={profile}", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as chrome:
        try:
            result = await chrome_check(profile, origin, configurations)
        finally:
            chrome.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                chrome.wait(timeout=5)
            if chrome.poll() is None:
                chrome.kill()
            await runner.cleanup()

    rows = [json.loads(line) for line in metrics.read_text().splitlines()]
    errors = [row["event"] for row in rows if row["event"].endswith("_error") or row["event"] == "metrics_dropped"]
    assert not errors, errors
    captures = [row for row in rows if row["event"] == "browser_capture"]
    assert len(captures) == len(configurations)
    for (key, settings), capture in zip(configurations.items(), captures, strict=True):
        room_key = capture["room"]
        room = [row for row in rows if row.get("room") == room_key]
        frames = [row for row in room if row["event"] == "frame"]
        rates = [row["frames_per_second"] for row in room if row["event"] == "frame_rate"]
        ends = [row for row in room if row["event"] == "preprocessing_end"]
        latency = [row for row in room if row["event"] == "preprocessing_latency"]
        modes = [row for row in room if row["event"] == "preprocessing_mode"]
        events = Counter(row["event"] for row in room)
        assert len(frames) >= (5800 if key == "C" else 1100) and len(rates) >= 11
        assert 95 < statistics.median(rates) < 105
        assert {(r["sample_rate"], r["channels"], r["duration_ms"]) for r in frames} == {(48000, 1, 10.0)}
        assert events["test_tone_sent"] >= 1 and events["browser_disconnected"] == 1
        assert events["audio_input_levels"] >= 11
        assert capture["noise_suppression_requested"] is (settings.noise_mode == "webrtc")
        assert any(r.get("codec") == "audio/opus" for r in room if r["event"] == "browser_webrtc")
        assert modes and all(all(row[name] == value for name, value in settings.as_dict().items()) for row in modes)
        assert ends and all(row["output_rate"] == 16000 and
                            row["output_samples"] == row["input_samples"] // 3 == cursors[(room_key, row["track_sid"])]
                            for row in ends)
        assert sum(row["input_samples"] for row in ends) == 480 * len(frames)
        assert sum(row["frames"] for row in latency) == len(frames)
        gaps = [r["interarrival_ms"] for r in frames if r["interarrival_ms"] is not None]
        process = [r for r in rows if r["event"] == "process"
                   and frames[0]["arrival_ns"] + 5e9 <= r["monotonic_ns"] <= frames[-1]["arrival_ns"]]
        assert process
        result[key].update({
            "settings": settings.as_dict(), "frames": len(frames), "fps_median": statistics.median(rates),
            "interarrival_median_ms": statistics.median(gaps), "interarrival_max_ms": max(gaps),
            "process_samples": [{"cpu_percent": r["cpu_percent"], "peak_rss_bytes": r["peak_rss_bytes"]}
                                for r in process],
            "input_samples": sum(row["input_samples"] for row in ends),
            "output_samples": sum(row["output_samples"] for row in ends),
            "sample_accounting_error": 0,
            "application_max_inflight_per_track": 1, "sdk_receive_queue_capacity": 8,
            "sdk_queue_depth": None, "sdk_receive_drops": None,
            "latency_stage_windows_ms": [r["stages_ms"] for r in latency],
            "media_span_seconds": (frames[-1]["arrival_ns"] - frames[0]["arrival_ns"]) / 1e9,
        })
    if "C" in selected and "C" not in result:
        result["C"] = {"skipped": "RNNoise not installed"}
    output.write_text(json.dumps({"kind": "live_chrome_synthetic", "configurations": result}, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--configurations", nargs="+", choices=CONFIGURATIONS, default=list(CONFIGURATIONS))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="voice-a-phase2-") as temp:
        asyncio.run(asyncio.wait_for(main(temp, args.output, args.configurations), 210))
