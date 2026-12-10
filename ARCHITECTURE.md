# Transport architecture

The browser serves as the microphone publisher and remote audio subscriber. LiveKit Cloud handles signaling, ICE traversal, WebRTC media forwarding, and Opus negotiation. The Python participant subscribes to microphone audio and can publish a short smoke-test tone when enabled.

1. The aiohttp server serves the page and a locally installed LiveKit JavaScript SDK from loopback. The browser requests ordinary mono microphone capture with browser echo cancellation enabled by default and independently selectable before connecting. Browser noise suppression is independently selectable and defaults to on. Automatic gain control is independently selectable and defaults to on.
2. A same-origin POST to `/token` creates a private, randomly named room by connecting its Python receiver. The endpoint returns a five-minute room-scoped JWT with a random participant identity. The JWT allows publishing a microphone track and subscribing to audio. The signing secret stays in Python. The default receiver grant is subscribe-only.
3. LiveKit RTC delivers an asynchronous stream of decoded PCM to `consume`. Future stages can implement its optional async frame callback. Keep callback work bounded or hand frames off to a bounded worker queue.
4. LiveKit manages transient network recovery. Each session has a join deadline and a short grace period for participant reappearance. Receiver disconnect ends the session. Server shutdown cancels session tasks, closes audio streams and rooms, and flushes queued metrics.
5. The browser records the requested echo cancellation, noise suppression, and automatic gain control values, reported track settings, and selected outbound WebRTC statistics. The backend records receiver stats and per-frame metadata. A bounded queue batches JSONL writes on a worker thread.

The RTC and API SDKs cover media transport and token signing directly. Agent dispatch and agent sessions can be introduced if later phases need them. aiohttp keeps HTTP and receiver lifecycle in one asynchronous process. Native HTML and JavaScript keep the browser setup small.

## Local token endpoint

The service binds to `127.0.0.1:8080`, validates the Host header and POST Origin, limits concurrent sessions, and prevents caching token responses. Every browser connection gets a fresh room. If deploying beyond loopback, add user authentication, TLS, and rate limits before exposing token issuance.

## Audio format

Browser capture and codec clock rate are separate from decoded PCM. The browser requests mono and leaves format negotiation to LiveKit/WebRTC. LiveKit's Python AudioStream output contract requests 48 kHz, one channel, and leaves frame size at the SDK default. PCM is passed through from that SDK stream without application-level resampling, batching, or processing. The SDK or browser can internally convert source formats to honor these interfaces. The eight-frame receive queue bounds application-side latency if the consumer stalls.

Official references: [LiveKit Python AudioStream](https://docs.livekit.io/reference/python/livekit/rtc/audio_stream.html), [LiveKit JavaScript SDK](https://docs.livekit.io/reference/client-sdk-js/), [LiveKit token grants](https://docs.livekit.io/frontends/reference/tokens-grants/).


## Acoustic echo cancellation

The browser passes the selected Boolean `echoCancellation` constraint to LiveKit when creating the microphone track. A new connection acquires a new track with the selected microphone processing settings. The browser reports the resulting track's `getSettings()` value alongside the request. The underlying implementation, including whether it uses AEC3, is browser- and device-dependent.

Remote audio takes the normal LiveKit-attached HTML audio path to the browser output device. The microphone meter uses an analyser without connecting it to an audio output. The backend receives the browser's transmitted audio and applies no additional echo cancellation.

Browser capture interfaces: [MediaTrackConstraints.echoCancellation](https://developer.mozilla.org/en-US/docs/Web/API/MediaTrackConstraints/echoCancellation) and [MediaStreamTrack.getSettings()](https://developer.mozilla.org/en-US/docs/Web/API/MediaStreamTrack/getSettings).


## Browser noise suppression

The capture options builder maps the checkbox to the LiveKit `noiseSuppression` Boolean constraint independently of `echoCancellation`. It is applied when acquiring a microphone track, with no added server-side processing or audio buffering. Audio diagnostics show the request and the setting returned by `getSettings()`. The browser can omit a setting or report a different value. A future backend noise suppression mode can request browser suppression off at the same capture options boundary.

Browser capture interface. [MediaTrackConstraints.noiseSuppression](https://developer.mozilla.org/en-US/docs/Web/API/MediaTrackConstraints/noiseSuppression)

## Optional RNNoise

The token endpoint validates and binds a mutually exclusive suppression mode to each room session. The browser only enables its native suppression in WebRTC mode and requires the browser to report suppression off before requesting RNNoise. RNNoise processes one 480-sample, 48 kHz mono PCM16 frame at a time via the Xiph C API. A worker serializes frames per stream, and a lock protects native cleanup during cancellation. The SDK receive queue is capped at eight frames.

## Browser gain control and input diagnostics

Automatic gain control is an independent capture constraint that defaults on. The backend measures approximately one-second windows of the received 48 kHz PCM before optional RNNoise. RMS and peak are normalized to full scale. Clipping counts samples at either PCM16 endpoint, and near-zero indicates RMS at or below 0.001. These diagnostics are amplitude observations. They do not classify voice activity or identify the browser's AGC implementation.

## Backend PCM pipeline

Each subscribed microphone track owns an `AudioPipeline` configured by validated `AudioSettings` at token issuance. The settings select browser AEC and AGC, one suppression mode, and 16 kHz resampling. The browser controls the internal ordering of its native processing stages. The Python worker measures incoming signal levels, runs RNNoise when selected, then runs the continuous PCM16 SoXR stream when enabled. SoXR's LQ preset retains speech-band response with shorter buffering than the tested MQ/HQ presets. Python-SoXR and libsoxr are LGPL-2.1-or-later.

The receiver awaits one worker job per track with an eight-frame SDK receive buffer. There is no additional frame backlog in the application. The SDK does not expose occupancy or overwrite counters through its public audio stream interface. On disconnect or shutdown, the receiver finishes any in-flight job and drains pending SoXR output. A replacement track acquires fresh state.

Future VAD and ASR can supply an async `on_audio(room_name, track_sid, chunk)` to `create_app`. `PcmChunk` contains read-only, mono PCM16, the sample rate, a zero-based start sample within the track, and its initial backend arrival reference. Chunk lengths vary. Use `start_sample / sample_rate` for position within the delivered sample sequence. The reference is local and does not establish capture time or account for an upstream dropout. Keep consumers prompt because delivery is serialized with the worker. The default pipeline discards output after processing and stores only metrics.

## Speech perception

The existing async PCM callback remains the integration boundary. Speech perception is opt-in. A room-scoped consumer feeds each 16 kHz chunk to the provider-independent ASR stream first, then to a separate bounded Silero worker. Neither speech hysteresis nor pre-roll gates provider audio. Room shutdown drains SoXR, completes the provider protocol, and retires per-track model and provider state.

Silero v6.2.1 runs on a shared native ONNX Runtime 1.24.4 CPU session with one inference thread. Each track keeps its own recurrent state and 64 samples of left context. The adapter accumulates 512 samples per inference and resets on a discontinuity. The local activity policy provides start and stop hysteresis and 256 ms of bounded pre-roll. It does not decide conversational turns. An overflowing detection queue reports the removed sample range, and the next window resets the detector.

Saaras v4 realtime receives consecutive 100 ms PCM16 packets and a shorter final packet through an aiohttp WebSocket. The provider uses automatic language detection and code-mixed finals, with fast partial hypotheses and provider VAD endpointing. The wire protocol supports manual speech start, end and flush, but this phase uses provider VAD for recognition boundaries. Each track has a 40-packet outbound limit and one controlled reconnect. Reconnect uses queued audio that has never been sent. Unconfirmed spans are logged, because a WebSocket send is not provider acknowledgment. Overflow terminates the affected ASR stream and reports where delivery stopped.

Only the Sarvam adapter implements provider-specific protocol details. Optional travel keyterms are sent through the provider's native query parameter. Room snapshots keep up to 64 finals plus the latest partial and expose raw and deterministic normalized forms. The server signs LiveKit tokens as before and keeps the Sarvam key server-side. Speech metrics contain timing and sample offsets, not live transcript text.

The pinned model SHA-256 is checked at load. See the installer and upstream licenses. [Silero model and license](https://github.com/snakers4/silero-vad/tree/v6.2.1) · [Saaras realtime protocol](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming) · [Native keyterms](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/how-to/keyterms)

## Comparative ASR and evaluation

Sarvam and the experimental AssemblyAI 3.7 Realtime Agent adapter share the same bounded speech-stream interface. AssemblyAI paces binary audio, maps Turn revisions to partials and finals, suppresses repeated turn IDs and tracks the provider's session-duration billing. Its explicit shutdown can request provider finalization of an active partial before sending Terminate. Provider boundaries remain recognition events only.

Phase 3.1 compares prerecorded, wire-level, application, and browser routes. It keeps raw, normalized and optional ICU script-aligned metrics separate. Semantic number and exact entity-alias scoring operate in evaluation only. The standalone recorder keeps consented natural audio outside the synthetic fixture and live provider pipelines.

## Conversational turn-taking

Phase 4 is opt-in on top of the existing room, track, continuous ASR, VAD and playback paths. `SpeechService` owns one `TurnManager` per room with one active microphone track. The existing Silero worker supplies 32 ms probability windows. The independent ASR connection supplies revision and finalized-segment events. Neither gates the other or changes the Phase 3.2 Sarvam settings or startup buffering. A finalized recognition segment alone never commits a conversational turn.

The manager tracks listening, user speech, possible end, committed turn, agent playback and interruption on the 16 kHz sample clock. It measures silence from the last voiced window so provider recognition delay can overlap the silence timer. An unfinished or newly revised transcript can defer a decision, as can missing evidence for a resumed segment. A provider final can settle a pending revision without another stability timeout. After roughly 1.8 s of delivered silence, the manager commits the available useful text with an explicit timeout reason or reports no usable transcript and resets. It records transitions in HOLD reason and each EOT decision. Text stays out of timing telemetry.

Fixed endpointing uses one of four silence thresholds. Adaptive endpointing also uses Silero probability and duration, lexical completion hints, fillers, unfinished connectors and revision timing. Punctuation is omitted from the heuristic. Smart Turn v3.2 can substitute an acoustic completion decision with an 8 s bounded PCM context. It uses at most one pending request per track and a shared worker slot. Results must still match the current track, generation and speech-end sample. The transcript guards and deadline apply in every mode. The prototype selects fixed 600 ms from the matched evaluation.

Partials revise provisional text. Finals contribute provider segments, deduplicated by connection-scoped IDs and sample spans where provided. Candidate spoken corrections preserve their marker, token index and source, and the committed transcript retains both the original and correction. Raw turn history and final segments are bounded. A truncation flag makes an overflow visible. The separate raw transcript feed can still display a late provider final after a committed turn. Such a final does not rewrite that turn. Untimed orphan finals following a prior turn are flagged and excluded where the turn manager cannot associate them.

Playback uses a generation-specific cancellation hook. Sustained speech across multiple windows confirms an interrupt and retains the first candidate sample. The manager invalidates the old generation before the callback runs and immediately resumes the user turn. Simulated playback cancels its task, clears the 40 ms RTC source queue and unpublishes the track. Browser and WebRTC playout buffers are outside that queue. The VAD confirmation can reject brief spikes and some non-speech input. It has no independent near-end speaker identity or echo attribution.

## Phase 5 turn and cancellation contract

Register synchronous `on_commit(CommittedTurn)` and `on_interrupt(Interruption)` callbacks at `SpeechService.open_room`. Callbacks should hand off work to a managed queue or task and return promptly. The browser snapshot is a diagnostic view, while the callbacks carry the integration records.

| Event | Fields and semantics |
| --- | --- |
| `CommittedTurn` | `session_id`, `track_id`, `turn_id`, `generation_id`, raw `transcript`, `raw_history`, `finalized_segments`, `speech_start_sample`, `speech_end_sample`, `decision_sample`, `sample_rate`, optional `confidence`, `repairs`, `used_partial`, `reason`, and `history_truncated`. |
| `Interruption` | `session_id`, `track_id`, cancelled `generation_id`, preserved `speech_start_sample`, confirmation `decision_sample` and `confirmation_ms`. |

Samples are offsets from the start of that delivered microphone track. `turn_id` increases within a room and identifies a committed user turn. `generation_id` is a lease for resulting work. Check `manager.is_current(generation_id)` before accepting a delayed result, and use `start_playback(generation_id)` to transition from a committed turn. Call `playback_finished(generation_id)` when playback drains. A stale playback completion cannot override a newer turn. Room or track teardown invalidates the lease. The simulated transport implements `cancel_response(generation_id)`, which returns whether it cancelled the matching work and cleared its local queue. Future streaming generation should cancel its producer and discard queued or delayed chunks for that same lease.

Travel intelligence should consume one commit per turn. A timeout, partial, missing resumed segment, or truncated history is a signal to consider clarification before acting. Repair candidates mark a possible spoken correction. Determine their meaning in Phase 5 while preserving the original evidence. Confidence is optional provider metadata. The current Sarvam path can omit it.

## Travel intelligence

The optional `--travel-intelligence` flag binds a `LiveTravel` adapter to the existing Phase 4 callbacks. A committed turn starts an asynchronous, room-owned job. Intent rules and typed slot extraction run first, then registry lookup and dialogue updates. Clarification blocks dispatch when required values are absent, ambiguous, conflicting, or provisional. The local registry keeps cities, railway stations, and airports as distinct records with canonical IDs, India-focused aliases, and source links.

Each room owns a `TravelDialogue` with confirmed slots, unresolved mentions, pending issues, the last tool result and its generation, and bounded previous-turn references. A correction changes just its named slots. A new intent or explicit reset can clear the task. A partial transcript or a turn missing a resumed segment requires the user to repeat the request. Replacing a room job cancels its pending task. The Phase 4 generation lease is checked before state update and again before publishing tool output. The interruption callback cancels matching work, and room cleanup removes its state. Live transcripts and identifiers stay in the local transcript and diagnostic feed.

The tool dispatcher validates typed arguments and canonical location kinds before execution, checks the response shape, bounds execution time, and retries once for timeouts or rate limits. Every response is simulated. Prices are integer paise. Round-trip results carry compatible partner IDs with combined budgets and chronological ordering enforced. Date resolution uses a timezone-aware reference in `Asia/Kolkata`. The benchmark injects a fixed reference. A known unqualified hour can remain visible alongside a time clarification.

## Phase 6 structured result contract

Supply a synchronous `on_result(StructuredResult)` to `LiveTravel` for in-process integration, or await `TravelDialogue.consume(turn, current, reference)`. The callback runs only for the latest owned job with a current Phase 4 generation. A discarded or cancelled job produces no result. The existing browser transcript endpoint exposes the latest result for diagnostics.

| Field | Phase 6 use |
| --- | --- |
| `session_id`, `turn_id`, `generation_id`, `committed_transcript`, `reference_time` | Associate response work with the originating committed turn and reference clock. |
| `intent`, `effective_intent`, `extraction`, `validated_slots`, `canonical_entities`, `entity_candidates` | Inspect the rule decision and slot evidence. Display confirmed names and IDs. Ranking scores are uncalibrated. A candidate alone is insufficient for tool execution. |
| `dialogue_state`, `clarification` | Ask the provided question if clarification is present. Treat previously confirmed slots as historical where a pending adjustment is unresolved. |
| `tool_arguments`, `tool_result`, `error`, `latency_ms` | Ground response text in the current tool result, including simulated status, offer expiry, currency and compatible itinerary partners. Use structured failures to explain why a request could not run. |

Use `tool_result` on the current record for grounding. `dialogue_state.last_tool_result` is historical and carries its own generation ID. A Phase 6 generator or TTS producer should check the lease before publishing and cancel matching work on the separate Phase 4 interruption callback. This phase supplies no response generation or streaming TTS.

## Grounded voice response and playback

`--voice-agent` uses the frozen Sarvam recognizer and fixed 600 ms turn policy. The room subscribes to the existing travel result callback. A `VoiceAgent` owns a bounded history, a language preference, and a room-local TTS connection. The response job carries the same session, turn and generation as the travel result. It checks the generation before rendering, after optional hosted planning, after publication and before every PCM frame submission. A speech onset that changes the generation cancels stale thinking work. Confirmed barge-in additionally clears the active local source queue via the existing interruption callback.

The renderer checks result type, tool/argument association, quote validity, passenger count, route, date and itinerary pairing before speaking factual values from the current typed result. Refund math is validated and the stated refund comes from the tool amount. The rendering layer separately formats display values and speech text using integer paise, exact service numbers, and language-specific number and clock rendering. Transport telemetry includes lengths, sample counts and timings. Spoken contents stay in the local browser's room-scoped diagnostics.

General travel questions can send a bounded, redacted text prompt to Gemini 2.5 Flash-Lite through OpenRouter. Strict schema admits a single approved topic. The local renderer owns the complete phrase for each topic. The hosted planner receives no tool definitions or tool results and can emit neither a price nor a new claim. Timeout and schema failure use a deterministic fallback. Search, clarification, status, fare, refund and cancellation-policy responses use the deterministic renderer directly.

Sarvam Bulbul v4 Flash accepts sentence fragments over a reusable WebSocket, then a flush. The response job consumes audio while it is being produced. Cancellation discards that socket before any subsequent reply. Hosted errors before the first bytes can use the optional eSpeak NG batch fallback. A failure after partial output stops the utterance to prevent replay. The LiveKit bridge feeds 10 ms mono PCM frames at the source's 24 kHz sample rate. It awaits the SDK's 40 ms queue and holds at most one bounded decoded provider chunk in the frame loop. The local voice fallback uses SoXR to convert the synthesized WAV to that source rate.

The browser joins combined conversation history, current validated offers, status and diagnostics from the existing room feed. Agent playback state starts with the current RTC source path and ends when the local source drains. A browser receiver or physical speaker can play on a different clock and retain additional audio after the local queue is cleared. The demo does not measure acoustic echo rejection.

## Phase 7 latency and reliability

The 16 kHz sample clock timestamps speech activity and turn decisions. Server telemetry uses monotonic timestamps for ASR packet queue entry and socket submission, provider events, conversational commitment, travel extraction, entity and tool work, rendering, synthesis and LiveKit submission. Socket submission confirms the local send API returned. Browser fixture scheduling and decoded PCM use the browser's own monotonic clock. Compute durations within each clock domain.

Optional search speculation starts after a partial remains stable for 200 ms of delivered audio. A room owns at most one active draft. Only a complete mock flight or train search can start. The final turn runs the normal extraction and dialogue path. A fresh result can be reused if the room, generation and typed request fingerprint match. Revisions, retirement and disconnect cancel the draft. The response layer only sees committed results.

The TTS bridge streams 10 ms PCM frames into a 40 ms LiveKit source queue and carries only a partial frame across chunks. The hosted synthesizer reuses one room-scoped socket, retires it on failed or cancelled synthesis and avoids reissuing a 402 request in the same room. Optional room preconnection sends no transcript or synthesis request. Disconnect cancels the preconnection task before closing the synthesizer. Local eSpeak fallback performs WAV conversion off the event loop. [Phase 7 evaluation](docs/latency_optimization.md)

## Final demo pipeline

```mermaid
flowchart LR
    A[Microphone] --> B[Browser AEC, noise suppression and AGC]
    B --> C[WebRTC Opus and LiveKit]
    C --> D[Decoded PCM and SoXR 16 kHz mono]
    D --> E[Silero VAD]
    D --> F[100 ms packets and Saaras streaming ASR]
    E --> G[Conversational turn manager]
    F --> G
    G --> H[Intent and slot extraction]
    H --> I[Contextual entity resolution]
    I --> J[Typed dialogue state]
    J --> K[Validated simulated tools]
    K --> L[Grounded renderer]
    J --> L
    L --> M[Speech text normalization]
    M --> N[Bulbul streaming TTS or eSpeak fallback]
    N --> O[LiveKit return PCM]
    O --> P[Browser playback]
```

VAD and ASR run in parallel on the delivered PCM timeline. Startup audio uses a bounded FIFO while the ASR connection comes up. During synthesis and playback, new microphone audio still reaches VAD and ASR. The server routes each response and interruption by room, track and generation. The browser dashboard uses committed evaluation artifacts and the offline replay server does not create a LiveKit or provider session.

### Normal travel search

```mermaid
sequenceDiagram
    participant B as Browser
    participant V as VAD and ASR
    participant T as Turn manager
    participant D as Dialogue and tools
    participant S as Renderer and TTS
    B->>V: Microphone audio over LiveKit
    par Acoustic evidence
      V->>T: Silero speech windows
    and Recognition evidence
      V->>T: Partial revisions and final segments
    end
    T->>D: Commit validated transcript evidence with generation
    D->>D: Extract slots, resolve canonical IDs, validate mock search
    D->>S: Typed tool result
    S->>B: Grounded response text and streaming return audio
```

### Multi-turn correction

```mermaid
sequenceDiagram
    participant U as User
    participant T as Turn manager
    participant D as Dialogue
    participant K as Mock search
    U->>T: Actually, three passengers
    T->>D: New committed turn, correction evidence and generation
    D->>D: Preserve route and date, update passengers, revalidate
    D->>K: Search with the revised request
    K-->>D: Current-generation offer
    D-->>U: Updated simulated option
```

### Barge-in and cancellation

```mermaid
sequenceDiagram
    participant U as Browser
    participant V as VAD and turn manager
    participant R as Response task
    participant L as LiveKit source
    R->>L: Submit current generation audio
    U->>V: Speak while the return track plays
    V->>V: Confirm foreground candidate for 160 ms
    V->>R: Retire old generation and cancel task
    R->>L: Clear queued PCM and retire track
    V->>V: Keep interrupt onset and accumulate the new turn
```

### Ambiguous entity clarification

```mermaid
sequenceDiagram
    participant T as Turn manager
    participant D as Dialogue
    participant E as Entity resolver
    participant R as Renderer
    T->>D: Commit request with ambiguous station name
    D->>E: Resolve with mode and city context
    E-->>D: Candidates without a confident selection
    D->>D: Keep unresolved slot and hold tool dispatch
    D->>R: Structured clarification
    R-->>T: Question is ready for audio playback
```

A finalized phrase that ends in a route connective waits until the existing transcript deadline for more evidence. When usable transcript evidence is missing after substantive speech, a single recovery result asks for repetition without dispatching a tool. The existing generation floor rejects late segments after that commit.

The deterministic path handles validated travel searches, PNR, refund, ambiguity and tool failure. Eligible general questions can use a schema-bound Gemini topic selection before the renderer chooses the final answer. Hosted planner failures fall back to deterministic text. Fixed 600 ms tied fixed 800 ms at 1/23 false HOLD cutoffs on the Hindi replay and was 192 ms faster at the median. Phase 7 experiments found a false cutoff with shorter provider VAD and no consistent browser latency improvement with TTS preconnection. Speculation offered no useful gain with local simulated tools. Those options, phonetics, backend RNNoise, static keyterms and semantic turn detectors remain opt-in. [Final evaluation](docs/final_evaluation.md)

## Travel providers and product response

The validated dispatcher calls a backend implementing the same async request/result contract in live or mock mode. Live mode shares a loopback-server-owned HTTPS session across rooms, bounds each provider request, caps flight pagination, and cancels stale generation work. Provider error codes become typed outcomes. Numeric and slot parsing, the canonical registry and deterministic validation remain upstream. Provider cards are separate from simulated offers and have an explicit source and retrieval time.

The dialogue keeps a clarification slot and its candidate IDs and names within the current generation. A short affirmative is sufficient when one candidate exists. The budget preserves its total or per-passenger basis, and a fresh complete route or explicit restart clears obsolete journey preferences. The renderer returns display text and separate TTS phrases. The browser uses generation IDs to mark prior cards, shows confirmed journey state and retains the typed path. [Live capability matrix](docs/real_travel_integration.md)
