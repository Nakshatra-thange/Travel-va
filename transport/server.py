import argparse
import asyncio
import logging
import math
import os
import shutil
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from dotenv import dotenv_values

from perception.activity import ActivitySettings
from perception.assemblyai import AssemblyAIProvider
from perception.sarvam import SarvamProvider
from perception.service import SpeechService
from perception.travel import keyterms
from perception.vad import load_model

from .config import ROOT, Config
from .metrics import Metrics
from .pipeline import AudioSettings
from .preprocessing import NoiseMode, RNNoiseLibrary
from .room import Session

ORIGIN = "http://127.0.0.1:8080"
MAX_SESSIONS = 4
CLIENT_NUMBERS = {
    "elapsed_ms", "rtt_seconds", "jitter_seconds", "packets_lost", "packets_sent",
    "sample_rate", "channels", "codec_clock_rate", "codec_channels",
}
CLIENT_FLAGS = {
    "echo_cancellation_requested", "echo_cancellation",
    "noise_suppression_requested", "noise_suppression",
    "auto_gain_control_requested", "auto_gain_control",
}
CLIENT_EVENTS = {"connected", "reconnecting", "reconnected", "disconnected", "capture", "webrtc"}


@web.middleware
async def local_only(request, handler):
    if request.host != "127.0.0.1:8080":
        raise web.HTTPForbidden()
    if request.method == "POST" and request.headers.get("Origin") != ORIGIN:
        raise web.HTTPForbidden()
    return await handler(request)


def create_app(config, *, tone=False, simulated_agent=False, metrics_path=ROOT / "metrics" / "transport.jsonl",
               session_factory=Session, on_audio=None, speech=None, voice_factory=None, preconnect_tts=False,
               debug_recording=None, debug_consented=None, debug_recording_root=None):
    if simulated_agent and (speech is None or speech.turn_settings is None):
        raise ValueError("Simulated playback requires conversational turns")
    if voice_factory and (not speech or not speech.travel or not speech.turn_settings or simulated_agent):
        raise ValueError("Synthesized playback requires travel turns and exclusive playback ownership")
    if speech is not None and on_audio is not None:
        raise ValueError("Provide one audio consumer")
    from .debug_recording import DEFAULT_ROOT, debug_recording_consented, debug_recording_enabled, read_consent_file


    app = web.Application(middlewares=[local_only], client_max_size=16384)
    metrics = Metrics(metrics_path)
    active = {}
    active_sessions = {}
    rnnoise_library = None
    try:
        rnnoise_library = RNNoiseLibrary()
    except (OSError, AttributeError, RuntimeError):
        pass

    async def lifecycle(_app):
        writer = asyncio.create_task(metrics.run())
        process = asyncio.create_task(metrics.sample_process())
        try:
            yield
        finally:
            tasks = tuple(active.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            live_provider = getattr(speech.travel, "provider", None) if speech is not None else None
            if live_provider is not None:
                await live_provider.close()
            process.cancel()
            await asyncio.gather(process, return_exceptions=True)
            await metrics.queue.put(None)
            await writer

    async def own(session, ready):
        active_sessions[session.name] = session
        try:
            await session.connect()
            if not ready.done():
                ready.set_result(True)
            await session.wait()
        except Exception as error:
            metrics.emit("session_error", session.name, error_type=type(error).__name__)
        finally:
            if not ready.done():
                ready.set_result(False)
            try:
                await session.close()
            finally:
                active.pop(session.name, None)
                active_sessions.pop(session.name, None)
                if speech is not None:
                    speech.close_room(session.name)
                elif getattr(session, "debug", None):
                    session.debug.close()

    async def issue(request):
        try:
            settings = AudioSettings.from_query(request.query)
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid audio preprocessing settings.") from None
        if speech is not None and speech.turn_settings is not None and settings.noise_mode is NoiseMode.RNNOISE:
            raise web.HTTPBadRequest(text="Conversational turns require backend RNNoise off.")
        if speech is not None and not settings.resample:
            raise web.HTTPBadRequest(text="Speech perception requires 16 kHz backend output.")
        if settings.noise_mode is NoiseMode.RNNOISE and rnnoise_library is None:
            raise web.HTTPServiceUnavailable(text="RNNoise is unavailable on the server. Select another mode.")
        if len(active) >= MAX_SESSIONS:
            raise web.HTTPTooManyRequests(text="All local session slots are in use.")
        name = "phase1-" + uuid.uuid4().hex
        identity = "browser-" + uuid.uuid4().hex
        session_debug = None
        session_consent = request.query.get("debug_recording", "").casefold() in ("true", "1", "yes")
        if session_consent:
            enabled = debug_recording if debug_recording is not None else debug_recording_enabled()
            consented = debug_consented if debug_consented is not None else debug_recording_consented()
            if enabled and consented:
                from .debug_recording import open_room

                destination = debug_recording_root or read_consent_file().get("directory") or DEFAULT_ROOT
                session_debug = open_room(destination, name, consented=True)
        session_kwargs = {}
        if session_debug:
            session_kwargs["debug"] = session_debug
        session = session_factory(config, metrics, name, identity, tone, settings, rnnoise_library,
                                  on_audio=speech if speech is not None else on_audio, **session_kwargs)
        if speech is not None:
            if voice_factory:
                session.voice_agent = voice_factory(speech.travel.registry)
                session.preconnect_tts = preconnect_tts
                speech.open_room(name, session.emit, on_commit=session.voice_turn_committed,
                                 on_interrupt=session.interrupt_response, on_travel_result=session.schedule_voice, agent_snapshot=session.voice_agent.snapshot,
                                 on_generation=session.voice_generation_changed, **session_kwargs)
            elif simulated_agent:
                session.simulated_agent = True
                speech.open_room(name, session.emit, session.schedule_response, session.interrupt_response, **session_kwargs)
            else:
                speech.open_room(name, session.emit, **session_kwargs)
        ready = asyncio.get_running_loop().create_future()
        active[name] = asyncio.create_task(own(session, ready))
        if not await ready:
            raise web.HTTPBadGateway(text="The Python receiver could not connect to LiveKit.")
        return web.json_response(
            {"url": config.url, "token": config.token(name, identity, publish=True), "session": name, "noise_mode": settings.noise_mode, "audio": settings.as_dict(), "transcription": speech is not None and speech.provider is not None, "debug_recording": session_debug is not None, "travel_mode": ("live" if speech and speech.travel and speech.travel.provider else "mock")},
            headers={"Cache-Control": "no-store"},
        )

    async def ingest(request):
        if request.match_info["session"] not in active:
            raise web.HTTPNotFound()
        try:
            row = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(row, dict) or not isinstance(row.get("event"), str) or row["event"] not in CLIENT_EVENTS:
            raise web.HTTPBadRequest()
        fields = {}
        for name in CLIENT_NUMBERS:
            value = row.get(name)
            if type(value) in (int, float) and -1e15 <= value <= 1e15 and math.isfinite(value):
                fields[name] = value
        for name in CLIENT_FLAGS:
            if isinstance(row.get(name), bool):
                fields[name] = row[name]
        codec = row.get("codec")
        if isinstance(codec, str) and len(codec) <= 40 and codec.startswith("audio/") and codec[6:].isalnum():
            fields["codec"] = codec
        metrics.emit("browser_" + row["event"], request.match_info["session"], **fields)
        return web.Response(status=204)

    cloud = urlsplit(config.url).hostname
    cloud_origins = ""
    if cloud and cloud.endswith((".livekit.cloud", ".livekit.run")):
        cloud_origins = " wss://*.livekit.cloud https://*.livekit.cloud wss://*.livekit.run https://*.livekit.run"
    signal_origin = config.url.rstrip("/")
    connect_sources = f"'self' {signal_origin} https://{signal_origin[6:]}{cloud_origins}"

    async def index(_request):
        return web.FileResponse(ROOT / "web" / "index.html", headers={
            "Content-Security-Policy": f"default-src 'self'; connect-src {connect_sources}; "
                "media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'",
            "Permissions-Policy": "microphone=(self), camera=()",
        })

    async def javascript(_request):
        return web.FileResponse(ROOT / "web" / "app.js")

    async def sdk(_request):
        return web.FileResponse(ROOT / "node_modules/livekit-client/dist/livekit-client.umd.js")

    async def transcripts(request):
        snapshot = speech.snapshot(request.match_info["session"]) if speech is not None else None
        if snapshot is None:
            raise web.HTTPNotFound()
        return web.json_response(snapshot, headers={"Cache-Control": "no-store"})

    async def debug_event(request):
        name = request.match_info["session"]
        session = active_sessions.get(name)
        if session is None or not getattr(session, "debug", None):
            raise web.HTTPNotFound()
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict) or not isinstance(body.get("event"), str):
            raise web.HTTPBadRequest()
        event = body["event"][:120]
        fields = body.get("fields", {})
        if not isinstance(fields, dict):
            raise web.HTTPBadRequest()
        session.debug.event("browser_" + event, fields=fields)
        return web.Response(status=204)

    async def debug_audio(request):
        name = request.match_info["session"]
        session = active_sessions.get(name)
        if session is None or not getattr(session, "debug", None):
            raise web.HTTPNotFound()
        stream = request.match_info["stream"]
        if stream != "browser_mic":
            raise web.HTTPBadRequest(text="Only browser_mic uploads are accepted.")
        try:
            sample_rate = int(request.query.get("sample_rate", "48000"))
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not 8000 <= sample_rate <= 192000:
            raise web.HTTPBadRequest(text="Invalid sample rate.")
        pcm = await request.read()
        if len(pcm) > 1_000_000:
            raise web.HTTPBadRequest(text="Audio chunk is too large.")
        if len(pcm) % 2:
            raise web.HTTPBadRequest(text="PCM16 requires an even number of bytes.")
        session.debug.record_audio(
            "browser_mic", pcm, sample_rate, source="browser",
            sequence=request.query.get("sequence"), captured_monotonic_ms=request.query.get("captured_monotonic_ms"),
            captured_epoch_ms=request.query.get("captured_epoch_ms"), num_samples=len(pcm)//2,
        )
        return web.Response(status=204)

    async def inject_text(request):
        name = request.match_info["session"]
        session = active_sessions.get(name)
        if session is None or speech is None:
            raise web.HTTPNotFound()
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise web.HTTPBadRequest(text="Provide a text field.")
        text = body["text"].strip()
        if not text:
            raise web.HTTPBadRequest(text="Text cannot be empty.")
        if len(text) > 2000:
            raise web.HTTPBadRequest(text="Text is too long.")
        manager = speech.turns.get(name)
        if manager is None or not speech.travel:
            raise web.HTTPConflict(text="Travel conversation is not enabled.")
        if manager.track is None:
            raise web.HTTPConflict(text="Wait for the microphone track to connect, then send the typed turn.")
        if session.response:
            from perception.turns import Interruption

            old_generation = session.response[0]
            event = Interruption(
                session_id=name, track_id=manager.track or "text-input", generation_id=old_generation,
                speech_start_sample=manager.sample, decision_sample=manager.sample, confirmation_ms=0,
            )
            session.interrupt_response(event)
        committed = manager.submit_text(text)
        return web.json_response({
            "accepted": committed is not None,
            "session": name,
            "turn_id": committed.turn_id if committed else None,
            "generation_id": committed.generation_id if committed else None,
            "transcript": committed.transcript if committed else None,
            "bypass": "ASR only; dialogue, entities, tools, response generation and playback are shared",
        }, headers={"Cache-Control": "no-store"})

    app.cleanup_ctx.append(lifecycle)
    from .evaluation_web import add_evaluation_routes

    add_evaluation_routes(app)
    app.router.add_get("/", index)
    app.router.add_get("/app.js", javascript)
    app.router.add_get("/livekit.js", sdk)
    app.router.add_post("/token", issue)
    app.router.add_get("/transcripts/{session}", transcripts)
    app.router.add_post("/metrics/{session}", ingest)
    app.router.add_post("/debug/{session}/event", debug_event)
    app.router.add_post("/debug/{session}/audio/{stream}", debug_audio)
    app.router.add_post("/text/{session}", inject_text)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true", help="Serve verified traces and dashboard without credentials")
    parser.add_argument("--diagnostic-half-duplex", action="store_true", help="Send silence to ASR during agent playback; disables audio barge-in")
    parser.add_argument("--test-tone", action="store_true", help="Send a short tone when the browser joins")
    parser.add_argument("--asr-provider", choices=("off", "sarvam", "assemblyai"), default="off",
                        help="Enable optional live transcription (default off)")
    parser.add_argument("--travel-keyterms", action="store_true", help="Enable Sarvam travel keyterms")
    parser.add_argument("--endpointing", choices=("off", "fixed", "adaptive", "smart-turn"), default="off")
    parser.add_argument("--smart-turn-model", type=Path)
    parser.add_argument("--fixed-silence-ms", type=int, choices=(200, 400, 600, 800), default=600)
    parser.add_argument("--turn-timeout-ms", type=int, default=1800)
    parser.add_argument("--interrupt-ms", type=int, default=160)
    parser.add_argument("--interrupt-probability", type=float, default=.75)
    parser.add_argument("--simulate-agent", action="store_true", help="Play a cancellable test tone after each committed turn")
    parser.add_argument("--travel-provider", choices=("mock", "live"), default="mock")
    parser.add_argument("--local-tts-fallback", action="store_true", help="Explicitly allow local eSpeak diagnostic fallback")
    parser.add_argument("--voice-agent", action="store_true", help="Enable the travel voice agent")
    parser.add_argument("--response-language", choices=("auto", "en", "hi", "hinglish"), default="auto")
    parser.add_argument("--no-llm", action="store_true", help="Skip the optional hosted general-question classifier")
    parser.add_argument("--experimental-phonetics", action="store_true")
    parser.add_argument("--experimental-asr-vad-ms", type=int, choices=(800, 1000),
                        help="Experimental Sarvam server VAD silence override")
    parser.add_argument("--speculate-search", action="store_true",
                        help="Prepare optional speculative read-only travel searches")
    parser.add_argument("--preconnect-tts", action="store_true", help="Open a TTS socket when the LiveKit room connects")
    parser.add_argument("--no-local-tts-fallback", action="store_true")
    parser.add_argument("--travel-intelligence", action="store_true", help="Enable the local simulated travel tools")
    parser.add_argument("--vad", action="store_true", help="Enable local Silero speech detection without ASR")
    parser.add_argument("--vad-threshold", type=float, default=.5, help="Silero speech start probability")
    args = parser.parse_args()
    if args.diagnostic_half_duplex and not args.voice_agent:
        parser.error("--diagnostic-half-duplex requires --voice-agent")
    if args.replay:
        from .evaluation_web import replay_app

        web.run_app(replay_app(), host="127.0.0.1", port=8080, access_log=None)
        return
    if args.voice_agent:
        if (args.asr_provider not in ("off", "sarvam") or args.endpointing not in ("off", "fixed")
                or args.fixed_silence_ms != 600 or args.travel_keyterms or args.simulate_agent or args.test_tone):
            parser.error("--voice-agent uses the frozen Sarvam and fixed 600 ms configuration")
        args.asr_provider, args.endpointing, args.travel_intelligence = "sarvam", "fixed", True
    if not 0 <= args.vad_threshold <= 1:
        parser.error("--vad-threshold must be between zero and one")
    if args.travel_keyterms and args.asr_provider != "sarvam":
        parser.error("--travel-keyterms requires --asr-provider sarvam")
    if args.endpointing != "off" and (args.asr_provider != "sarvam" or args.travel_keyterms):
        parser.error("Conversational turns require Sarvam with the frozen configuration and keyterms off")
    if args.travel_intelligence and (args.endpointing != "fixed" or args.fixed_silence_ms != 600):
        parser.error("--travel-intelligence requires fixed 600 ms endpointing")
    if args.speculate_search and not args.travel_intelligence:
        parser.error("--speculate-search requires travel intelligence")
    if args.experimental_asr_vad_ms and args.asr_provider != "sarvam":
        parser.error("--experimental-asr-vad-ms requires Sarvam")
    if args.simulate_agent and args.endpointing == "off":
        parser.error("--simulate-agent requires conversational endpointing")
    from perception.turns import TurnSettings
    turns = None
    if args.endpointing != "off":
        try:
            turns = TurnSettings(args.endpointing, args.fixed_silence_ms, timeout_ms=args.turn_timeout_ms,
                                 interrupt_ms=args.interrupt_ms, interrupt_probability=args.interrupt_probability,
                                 recover_transcript=args.travel_intelligence)
        except ValueError as error:
            parser.error(str(error))
    turn_model = None
    if args.endpointing == "smart-turn":
        from perception.smart_turn import MODEL, SmartTurnModel
        try:
            turn_model = SmartTurnModel(args.smart_turn_model or MODEL)
        except (OSError, ImportError, ValueError) as error:
            parser.error(f"Smart Turn unavailable: {error}. See the Phase 4 setup in README.md")
    travel = None
    from voice_agent.providers import OpenRouterPlanner
    llm_key = os.environ.get("OPENROUTER_API_KEY") or dotenv_values(ROOT / ".env").get("OPENROUTER_API_KEY")
    planner = OpenRouterPlanner(llm_key) if llm_key and not args.no_llm else None
    if args.travel_intelligence:
        from travel_intelligence.dialogue import LiveTravel
        factory = None
        if args.travel_provider == "live":
            from travel_intelligence.providers import LiveProviders
            config_values = {**dotenv_values(ROOT / ".env"), **os.environ}
            aviation = config_values.get("AVIATIONSTACK_API_KEY")
            rail = config_values.get("RAIL_RADAR_API_KEY")
            if not aviation or not rail:
                parser.error("Live travel requires AVIATIONSTACK_API_KEY and RAIL_RADAR_API_KEY")
            if args.speculate_search:
                parser.error("Live provider requests require committed turns")
            factory = lambda registry: LiveProviders(registry, aviation, rail)
        travel = LiveTravel(phonetic=args.experimental_phonetics, speculate=args.speculate_search, provider_factory=factory, interpreter=planner)
    elif args.travel_provider == "live":
        parser.error("Live travel requires --voice-agent or --travel-intelligence")
    speech = provider = None
    if args.asr_provider == "sarvam":
        key = os.environ.get("SARVAM_API_KEY") or dotenv_values(ROOT / ".env").get("SARVAM_API_KEY")
        if not key:
            parser.error("SARVAM_API_KEY is missing")
        provider = SarvamProvider(key, keyterms=keyterms() if args.travel_keyterms else (),
                                  silence_duration_ms=args.experimental_asr_vad_ms)
    elif args.asr_provider == "assemblyai":
        env = {**dotenv_values(ROOT / ".env"), **os.environ}
        key = env.get("ASSEMBLYAI_API_KEY") or env.get("ASSEMBLY_API_KEY")
        if not key:
            parser.error("ASSEMBLYAI_API_KEY is missing")
        provider = AssemblyAIProvider(key)
    if args.vad or provider is not None:
        try:
            model = load_model()
        except (OSError, ValueError, ImportError):
            parser.error("Silero is unavailable. Install requirements and run sh scripts/install-silero.sh")
        speech = SpeechService(provider, model, ActivitySettings(
            start_threshold=args.vad_threshold, stop_threshold=min(.35, args.vad_threshold),
        ), turns=turns, turn_model=turn_model, travel=travel, half_duplex=args.diagnostic_half_duplex)
    try:
        config = Config.load()
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    if not (ROOT / "node_modules/livekit-client/dist/livekit-client.umd.js").is_file():
        parser.exit(2, "Browser SDK missing. Run npm ci first.\n")
    if args.preconnect_tts and not args.voice_agent:
        parser.error("--preconnect-tts requires --voice-agent")
    voice_factory = None
    if args.voice_agent:
        from voice_agent.orchestrator import VoiceAgent
        from voice_agent.providers import FallbackSynthesizer, LocalSynthesizer, SarvamSynthesizer

        executable = shutil.which("espeak-ng") if args.local_tts_fallback and not args.no_local_tts_fallback else None

        def voice_factory(registry):
            local = LocalSynthesizer(executable) if executable else None
            agent = VoiceAgent(registry, FallbackSynthesizer(SarvamSynthesizer(key), local, retry_transient=True), planner, concise=True)
            if args.response_language != "auto":
                agent.explicit = agent.language = args.response_language
            return agent

    logging.getLogger("livekit").setLevel(logging.ERROR)
    app = create_app(config, tone=args.test_tone, simulated_agent=args.simulate_agent,
                     speech=speech, voice_factory=voice_factory, preconnect_tts=args.preconnect_tts)
    web.run_app(app, host="127.0.0.1", port=8080, access_log=None, shutdown_timeout=5)


if __name__ == "__main__":
    main()
