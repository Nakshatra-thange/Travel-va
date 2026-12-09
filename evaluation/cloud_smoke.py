"""Bidirectional LiveKit Cloud smoke with a second Python participant."""

import argparse
import asyncio
import json
import logging
import statistics
import tempfile
from pathlib import Path

from aiohttp import ClientSession, web
from livekit import rtc

from transport.config import Config
from transport.server import ORIGIN, create_app


async def run(metrics_path, mode, seconds=6.5):
    delivered = 0
    tone = asyncio.Event()
    readers = []

    async def on_audio(_room, _track, chunk):
        nonlocal delivered
        assert chunk.sample_rate == 16000 and chunk.start_sample == delivered
        delivered += chunk.samples.size

    app = create_app(Config.load(), tone=True, metrics_path=metrics_path, on_audio=on_audio)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    room = rtc.Room()
    source = rtc.AudioSource(48000, 1, queue_size_ms=40)

    @room.on("track_subscribed")
    def subscribed(track, publication, _participant):
        if publication.name != "smoke-test-tone":
            return

        async def receive():
            stream = rtc.AudioStream.from_track(track=track, capacity=8)
            try:
                async for event in stream:
                    if any(abs(sample) > 100 for sample in event.frame.data):
                        tone.set()
                        break
            finally:
                await stream.aclose()

        readers.append(asyncio.create_task(receive()))

    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}"
        async with ClientSession(headers={"Host": "127.0.0.1:8080", "Origin": ORIGIN}) as http:
            async with http.post(endpoint + "/token", params={"noise_mode": mode}) as reply:
                assert reply.status == 200, f"token HTTP {reply.status}"
                grant = await reply.json()
        await asyncio.wait_for(room.connect(grant["url"], grant["token"]), 15)
        track = rtc.LocalAudioTrack.create_audio_track("synthetic-smoke", source)
        await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        frame = rtc.AudioFrame(bytes(960), 48000, 1, 480)
        for _ in range(round(seconds * 100)):
            await source.capture_frame(frame)
        await asyncio.wait_for(tone.wait(), 5)
    finally:
        for task in readers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await source.aclose()
        await room.disconnect()
        await runner.cleanup()

    rows = [json.loads(line) for line in metrics_path.read_text().splitlines()]

    def events(name):
        return [r for r in rows if r["event"] == name]

    frames = events("frame")
    formats = {(r["sample_rate"], r["channels"], r["duration_ms"]) for r in frames}
    codecs = {r["stats"].get("codec", {}).get("mimeType") for r in events("backend_webrtc") if r["kind"] == "codec"}
    errors = [r["event"] for r in rows if r["event"].endswith("_error") or r["event"] == "metrics_dropped"]
    assert len(frames) >= 500 and formats == {(48000, 1, 10.0)} and "audio/opus" in codecs
    assert not errors and tone.is_set() and events("test_tone_sent")
    end, = events("preprocessing_end")
    assert delivered == end["output_samples"] == end["input_samples"] // 3 == len(frames) * 160
    gaps = [r["interarrival_ms"] for r in frames if r["interarrival_ms"] is not None]
    return {
        "kind": "live_cloud_python_synthetic", "noise_mode": mode, "frames": len(frames),
        "formats": sorted(formats), "codecs": sorted(codecs), "return_tone_decoded": tone.is_set(),
        "backend_connect_ms": events("backend_connected")[0]["elapsed_ms"],
        "first_frame_ms": events("first_frame")[0]["since_subscription_ms"],
        "interarrival_median_ms": statistics.median(gaps),
        "interarrival_p95_ms": statistics.quantiles(gaps, n=100)[94],
        "interarrival_p99_ms": statistics.quantiles(gaps, n=100)[98],
        "interarrival_max_ms": max(gaps),
        "gaps": {str(ms): sum(gap > ms for gap in gaps) for ms in (20, 50, 100)},
        "first_pcm_output_ms": events("first_pcm_output")[0]["since_first_input_ms"],
        "worker_wait_window_max_p95_ms": max(r["p95_ms"] for r in events("worker_wait")),
        "fps_median": statistics.median(r["frames_per_second"] for r in events("frame_rate")),
        "output_samples": delivered, "output_rate": end["output_rate"],
        "process_samples": [{k: r[k] for k in ("cpu_percent", "peak_rss_bytes")} for r in events("process")],
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["off", "webrtc", "rnnoise"], default="webrtc")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seconds", type=float, default=6.5)
    options = parser.parse_args()
    if not 6 <= options.seconds <= 90:
        parser.error("seconds must be between 6 and 90")
    logging.getLogger("livekit").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as scratch:
        result = asyncio.run(asyncio.wait_for(run(Path(scratch) / "smoke.jsonl", options.mode, options.seconds), options.seconds + 40))
    report = json.dumps(result, indent=2) + "\n"
    if options.output:
        options.output.write_text(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
