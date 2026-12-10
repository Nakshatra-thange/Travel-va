# Travel Voice

Travel Voice is a multilingual Voice AI research prototype for Indian flight and train searches with live schedules or explicitly simulated inventory. It asks for missing details, applies corrections over multiple turns, validates a typed tool request and speaks a grounded answer while continuing to listen for interruptions. Live results include published timetables and supported flight tracking. The app cannot book tickets or verify live fares and seats.

The engineering problem is keeping a continuous audio conversation responsive while preventing unstable transcripts from becoming unsupported travel claims. The prototype supports English, Hindi and Hinglish and treats unresolved routes, missing fields and uncertain audio as reasons to clarify.

```mermaid
flowchart LR
    Mic[Microphone and browser audio processing] --> RTC[WebRTC and LiveKit]
    RTC --> Audio[PCM and SoXR]
    Audio --> VAD[Silero VAD]
    Audio --> ASR[Sarvam Saaras streaming ASR]
    VAD --> Turn[Conversational turn manager]
    ASR --> Turn
    Turn --> Travel[Typed travel dialogue and read-only providers]
    Travel --> Reply[Grounded renderer and text normalization]
    Reply --> TTS[Bulbul streaming TTS]
    TTS --> RTC
```

The stack uses Python and aiohttp, the LiveKit browser and server SDKs, SoXR and Silero, Sarvam Saaras v4 and Bulbul v4 Flash, RapidFuzz and Pydantic, and a vanilla HTML, CSS and JavaScript interface. Gemini 2.5 Flash-Lite via OpenRouter is optional for general travel questions. eSpeak NG provides local synthesis fallback.

## Setup and demo

Use native Python 3.11 or 3.12, Node.js 22 or newer, and Chrome for the synthetic Cloud benchmark. On macOS, install `espeak-ng` for the fallback voice and benchmark fixtures.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm ci
sh scripts/install-silero.sh
```

Populate `.env` with `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` and `SARVAM_API_KEY`. Set `OPENROUTER_API_KEY` only if using the optional planner. `ASSEMBLYAI_API_KEY` is for the experimental recognizer and historical comparisons. [Environment template](.env.example)

```sh
.venv/bin/python -m evaluation.final_evaluation --probe
.venv/bin/python -m transport.server --voice-agent --travel-provider mock
```

Open [the live demo](http://127.0.0.1:8080/) and [the evaluation dashboard](http://127.0.0.1:8080/evaluation). Connect, grant microphone permission, and wait for **Listening**. Ask for a Pune-to-Delhi flight tomorrow, then change the party to three passengers. Start a fresh session and omit the origin to trigger clarification. For barge-in, speak the correction while the agent is still speaking. Expand **Engineering diagnostics** to show capture settings, ASR finals, generation, tool output and timings.

If hosted services are unavailable, use `.venv/bin/python -m transport.server --replay` on a free port 8080. It serves saved, labeled Cloud events and the dashboard without LiveKit or Sarvam credentials. Replay has no live inference, microphone capture or audio. [Repeatable demo and physical verification](docs/final_evaluation.md#demo-checklist)

## Evaluation

The five prior suites cover 422 heterogeneous cases. Phase 8 adds 68 frozen text cases and 10 synthetic Cloud scenarios, bringing the tracked suite inventory to 500 cases. There is no pooled accuracy score. Phase 8 passed 21/30 new requests, 13/20 conversations and 16/18 challenge cases. The live synthetic holdout passed 2/10 scenarios end to end. All 12 turns returned decoded browser audio. The archived Phase 6 latency median was 2.45 seconds; the two successful Phase 8 scenarios measured a 2.71-second median.

Independent normalized WER was 5.59% for human English, 20.30% for human Hindi, 48.02% for human Hinglish and 12.13% for synthetic travel. The frozen grounding suite passed 42/42 and preserved 17/17 labeled numeric expressions. These are separate evaluations. [Final report](docs/final_evaluation.md) · [Historical evaluation](docs/evaluation.md)

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.final_evaluation --output /tmp/voice-a-final-text.json
.venv/bin/python -m evaluation.final_evaluation --cloud --output /tmp/voice-a-final-cloud.json
.venv/bin/python -m evaluation.latency_benchmark --output /tmp/voice-a-latency.json
```

The Cloud command sends synthetic speech through headless Chrome, LiveKit and paid providers. It probes availability once and retains failed observations. [Frozen labels](evaluation/final/holdout-v1.json) · [Local results](evaluation/results/phase8-text.json) · [Cloud results](evaluation/results/phase8-cloud.json)

## Repository map

| Directory | Responsibility |
| --- | --- |
| `web/` | Live voice interface, offline trace replay and evaluation dashboard |
| `transport/` | Loopback session server, LiveKit tracks, PCM processing and playback |
| `perception/` | VAD, ASR adapters, transcript accumulation and turn policy |
| `travel_intelligence/` | Intent and slots, entity registry, dialogue state and validated tools |
| `voice_agent/` | Grounded text, speech normalization, planner and synthesis |
| `evaluation/` | Frozen cases, benchmark runners and machine-readable outputs |
| `docs/` | Research findings and interview walkthrough |

## Limits and next steps

Late or incomplete ASR finals can trigger a repeat request even when the audio path is healthy. Code switching, accented place names and ambiguous station aliases remain the hardest inputs. Mock mode uses simulated inventory and tool responses. The cancellation test measures server queue clearance separately from audible speaker cutoff. The next evaluation should focus on consented conversational Hinglish, spoken station names and physical barge-in under echo and background speech. A real inventory integration would also require authentication, privacy controls, operational monitoring and provider-budget limits.

[Architecture and sequence diagrams](ARCHITECTURE.md) · [Latency experiments](docs/latency_optimization.md) · [Interview guide](docs/interview_guide.md)

## Live provider mode

The app can display Aviationstack tracking and published schedules and RailRadar train schedules. The current provider checks did not establish ticket pricing or booking availability. The explicit mock run still uses labeled simulation.

```sh
.venv/bin/python -m transport.server --voice-agent --travel-provider live
.venv/bin/python -m transport.server --voice-agent --travel-provider mock
.venv/bin/python -m transport.server --replay
```

Set `AVIATIONSTACK_API_KEY` and `RAIL_RADAR_API_KEY` in the local environment for live mode. eSpeak is opt-in with `--local-tts-fallback`. If hosted speech fails, the reply stays visible as text. [Capabilities and verification commands](docs/real_travel_integration.md)

The redesigned demo shows a journey summary, dialogue and expandable results. Say or type “Can you also check trains?” to switch modes and keep the cities, date, travellers and budget. Choose a specific station if asked. [Product verification and screenshots](docs/product_polish.md)
