# Travel Voice

**A multilingual, real-time Voice AI prototype for Indian flight and train discovery.**

Travel Voice supports conversations in **English, Hindi and Hinglish**: search a route, answer a clarification, switch between flights and trains, correct details mid-conversation, and interrupt the agent while it speaks.

**[Watch the Loom demo](https://www.loom.com/share/018f9dcf9465483c8c86ba8aa7d1df13)** · [Evaluation dashboard](#setup--demo) · [Engineering lessons & limitations](docs/PROBLEMS_AND_LIMITATIONS.md)

## 1. The problem

A travel voice agent must do more than transcribe speech. It needs to handle changing ASR hypotheses, Indian place names, incomplete requests, multi-turn corrections and real-time interruptions—**without losing journey context or inventing availability**.

Travel Voice connects streaming audio to a stateful travel dialogue, validates tool requests, and grounds spoken answers in returned data. **Live mode** shows supported published flight information and train schedules; **mock mode** is explicitly simulated. **It does not book tickets or verify fares or seat availability.**

## 2. Architecture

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

[Architecture and implementation details](ARCHITECTURE.md)

## 3. Tech stack

| Layer | Technologies |
| --- | --- |
| Real-time transport | **LiveKit**, WebRTC, Opus, Python **aiohttp** |
| Audio preprocessing | Browser AEC/NS/AGC, **SoXR**, optional RNNoise |
| Voice activity & ASR | **Silero VAD** (ONNX), **Sarvam Saaras v4** streaming |
| Turn-taking | Custom endpointing, transcript stabilization, barge-in cancellation |
| Travel intelligence | Intent/slot parsing, **RapidFuzz**, dialogue state, **Pydantic** validation |
| Tool integrations | **RailRadar** schedules, **Aviationstack** tracking/schedules, labeled mock tools |
| Response & speech | Grounded rendering, **Sarvam Bulbul v4 Flash**, optional Gemini via OpenRouter |
| Interface | HTML, CSS, JavaScript; live journey cards and diagnostics |

## 4. Setup & demo

Requirements: **Python 3.11/3.12**, **Node.js 22+**, Chrome, and hosted-service credentials.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm ci
sh scripts/install-silero.sh
```

Configure `.env` using [`.env.example`](.env.example): `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `SARVAM_API_KEY`. For live provider results, also configure `AVIATIONSTACK_API_KEY` and `RAIL_RADAR_API_KEY`.

```bash
# Reliable, explicitly simulated demo
.venv/bin/python -m transport.server --voice-agent --travel-provider mock

# Published schedule / flight-data mode
.venv/bin/python -m transport.server --voice-agent --travel-provider live
```

Open **http://127.0.0.1:8080/**, connect the mic and wait for **Listening**. Try: *“Find trains from Pune to Bhopal on December 15”*, then *“Make it three passengers”* or *“What about flights?”* Results show their source and whether they are simulated.

For a credential-free **recorded trace** (not live speech inference): `.venv/bin/python -m transport.server --replay`. Evaluation dashboard: **http://127.0.0.1:8080/evaluation**.

## 5. Evaluation

Results come from **different, separately scored suites**, not one pooled accuracy number. The original evaluation inventory contains **500 heterogeneous cases**, not 500 live voice conversations.

| Evaluation | Result | Scope |
| --- | --- | --- |
| ASR — human English | **5.59% WER** | 20 independent recordings |
| ASR — human Hindi | **20.30% WER** | 20 independent recordings |
| ASR — human Hinglish | **48.02% WER** | 20 code-switched lecture recordings |
| ASR — synthetic travel | **12.13% WER** | 40 frozen utterances |
| Turn-taking | **1/23 false HOLD cutoffs**, **91.7% EOT F1** | Fixed 600 ms policy, human Hindi replay |
| Place-name resolution | **92.3% top-1**, **100% recall@5** | Contextual reranking, frozen entity set |
| Grounded responses | **42/42**; numeric speech **17/17** | Frozen deterministic tests |
| Multi-turn dialogue | **115/115** labeled slot transitions | Updated text replay; **LLM disabled** |
| End-to-end voice — initial holdout | **2/10** tasks | Synthetic browser → LiveKit → providers |
| End-to-end voice — new rescue cohort | **4/6** tasks; **2.23 s** median successful audio onset | Small, separate synthetic Cloud cohort |

**Important:** The last figures are **not** physical-microphone reliability or a demonstrated 1.5-second latency target. Some dialogue/grounding tests evaluate the same cases after fixes. [Full evaluations](docs/evaluation.md) · [ASR validation](docs/asr_investigation.md) · [Cloud reliability follow-up](docs/reliability_rescue.md) · [Latency study](docs/latency_optimization.md).

## 6. Repository map

| Path | What it contains |
| --- | --- |
| `web/` | Voice interface, result cards, replay and dashboard |
| `transport/` | LiveKit sessions, PCM processing and playback |
| `perception/` | Silero, ASR adapters and turn manager |
| `travel_intelligence/` | Places, slots, dialogue state and tool validation |
| `voice_agent/` | Grounded responses and TTS |
| `evaluation/` | Frozen datasets, tests and result artifacts |
| `docs/` | Experiments, debugging notes and known limits |

**Read next:** [Problems solved and remaining limitations](docs/PROBLEMS_AND_LIMITATIONS.md) · [Live provider capabilities](docs/real_travel_integration.md) · [Final evaluation](docs/final_evaluation.md).
