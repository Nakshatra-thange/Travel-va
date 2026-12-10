# Interview guide

## 60-second introduction

I built a multilingual travel voice research prototype that can search simulated flight and train inventory, ask for missing details, apply corrections and handle interruptions. LiveKit carries audio both ways. The backend runs Silero and Sarvam streaming ASR in parallel. A conversational turn manager waits for transcript evidence before committing. A typed travel layer resolves canonical route IDs, validates the request and renders only facts supported by the simulated tool result.

The project is evaluated component by component. The independent human English WER was 5.59%, compared with 48.02% for Hinglish. In the final synthetic Cloud holdout, only two of ten scenarios passed the full task criterion, even though all twelve turns produced decoded audio. That exposed the difference between a functioning audio pipeline and a reliable travel task. The demo preserves those failed cases and includes a recorded-events fallback.

## Five-minute walkthrough

| Time | Explain | Open |
| --- | --- | --- |
| 0:00–0:50 | Browser AEC, noise suppression and AGC, Opus transport, short-lived LiveKit token, mono PCM through SoXR | [Browser](../web/app.js), [session server](../transport/server.py), [transport pipeline](../transport/pipeline.py) |
| 0:50–1:50 | Continuous ASR packets, bounded startup FIFO, Silero sample positions, provider finals versus conversational commitment | [ASR lifecycle](../perception/asr.py), [Sarvam adapter](../perception/sarvam.py), [turn manager](../perception/turns.py) |
| 1:50–2:50 | Rule-based intent and slots, RapidFuzz and context, ambiguity, canonical IDs and per-room state | [Parser](../travel_intelligence/parsing.py), [registry](../travel_intelligence/registry.py), [dialogue](../travel_intelligence/dialogue.py), [tool validation](../travel_intelligence/tools.py) |
| 2:50–3:50 | Grounded text, numeric normalization, optional topic planner, Bulbul PCM and eSpeak fallback | [Renderer](../voice_agent/render.py), [orchestrator](../voice_agent/orchestrator.py), [provider adapters](../voice_agent/providers.py) |
| 3:50–5:00 | Generation retirement, barge-in, measured latency, final holdout misses and dashboard | [Playback bridge](../transport/room.py), [dashboard](../web/evaluation.js), [final report](final_evaluation.md) |

### Which parts are learned

Silero is an existing pretrained local VAD model. Saaras v4, Bulbul v4 Flash and Gemini 2.5 Flash-Lite are hosted pretrained models. Smart Turn is an optional existing pretrained turn detector. No model was trained for the project. Custom orchestration covers packet pacing, readiness, evidence accumulation, turn commitment, cancellation and state transitions. SoXR, rule parsing, RapidFuzz ranking, Pydantic validation, mock offers, response rendering and number normalization are deterministic algorithms.

### Why these pieces

LiveKit provides browser media, transport statistics and two-way tracks. Browser processing keeps echo cancellation close to capture and playback. SoXR makes the provider PCM contract explicit. Silero supplies local evidence even while the recognizer or synthesis is waiting on the network. Saaras was chosen from the matched Hindi, Hinglish and English streaming experiments. RapidFuzz with context improves recognition of spelling variants while preserving abstention. Typed tool boundaries make it possible to reject wrong entities and stale offers before speech. Bulbul provides multilingual streaming PCM and eSpeak keeps synthesis demonstrable when the primary fails before first audio.

## Ten findings to remember

1. Phase 1 captured browser-enhanced audio with AEC, noise suppression and AGC.
2. The original synthetic corpus had 38.21% normalized WER; independent synthetic travel had 12.13%. The corpora and speech sources differ.
3. The independent human WERs were 5.59% English, 20.30% Hindi and 48.02% Hinglish.
4. The independent synthetic travel evaluation found 23/30 labeled entities. A human reviewer credited 31/31 numeric values while the parser credited 25/31.
5. On the matched 20-recording provider comparison, Sarvam performed better on the English, Hinglish and synthetic travel groups by normalized WER. Hindi normalized WER tied. AssemblyAI remained experimental due to earlier browser finalization failures.
6. Fixed 600 ms equaled fixed 800 ms at 1/23 false HOLD cutoffs in the human Hindi replay, with a 192 ms lower median delay.
7. All four digital foreground interruption cases triggered, but three of eight negative controls also triggered. Background speech is hard to distinguish from an interruption.
8. Phase 6 measured 2.45 s median to browser audio. Phase 7 showed a sub-millisecond final-to-commit median; waiting for the final dominated that stage.
9. Shorter provider VAD cut off a modeled turn. TTS preconnection improved direct first PCM but showed no consistent browser-level benefit. Mock speculation added complexity without useful savings on the real local mock.
10. The new holdout produced correct decoded task responses in 2/10 Cloud scenarios. The bounded repair behavior prevented uncertain first segments from becoming searches; it did not restore missing words.

[ASR investigation](asr_investigation.md) · [Latency work](latency_optimization.md) · [Evaluation dashboard](http://127.0.0.1:8080/evaluation)

## Production discussion

Production deployment would need real inventory adapters, authenticated access, short-lived room grants, tenant quotas, consent and retention controls. Operations should distinguish provider credit exhaustion, speech recognition errors, dropped queues and failed browser playback. Add offline reproducible recordings with accent coverage before changing the turn policy. Measure quality on physical devices and real speakers, including echo and privacy-sensitive contexts. Load-test bounded queues, provider connection limits, TTS concurrency and remote cancellation. Add uncertainty-aware selection confirmation before side-effecting actions.

## Thirty interview questions

| # | Question | Answer |
| --- | --- | --- |
| 1 | What problem does the project solve? | Turn continuous multilingual speech into validated simulated rail or flight requests and grounded spoken answers. |
| 2 | Why use WebRTC? | It provides real-time bidirectional media, Opus, jitter handling and transport statistics through the LiveKit SDK. |
| 3 | Where do AEC and AGC run? | In the browser capture stack. The application shows requested and reported settings. |
| 4 | Why convert to 16 kHz mono? | It matches VAD and ASR input and keeps a shared sample clock. |
| 5 | What makes resampling streaming? | SoXR state persists across chunks and drains when the track ends. |
| 6 | Why keep sending silence? | The provider-side VAD needs continuous timing and can use silence to finalize recognition. |
| 7 | How do you prevent losing speech during startup? | Preserve bounded pre-ready PCM and drain it in order at the original cadence before entering listening. |
| 8 | What does Silero predict? | A speech probability for each audio window. It supplies acoustic evidence without transcribing words. |
| 9 | What is a provider final? | A stable ASR segment. The turn manager can wait for the end of the conversational turn or a resumed segment. |
| 10 | Why use fixed 600 ms? | It tied 800 ms on sampled Hindi false cutoffs with lower median delay and had stronger reliability than the faster alternatives on that replay. |
| 11 | Why does a 600 ms policy still take 1.5 s? | It also needs transcript evidence. The local silence wait overlaps provider endpointing, and the final often arrives after both the speech and local threshold. |
| 12 | When does the app request repetition? | When the bounded wait runs out with missing, partial or clearly truncated transcript evidence. |
| 13 | How do you handle out-of-order finalized events? | Provider/sample identity and generation-aware checks deduplicate finals and reject transcript evidence below the retired sample floor. |
| 14 | How does an interruption stop speech? | The turn manager confirms speech over multiple VAD windows, retires the generation, cancels the response task and clears the LiveKit source queue. |
| 15 | Is queue clearance the same as acoustic cutoff? | No. Browser buffering and physical output happen downstream. The current exact cutoff measurement is server-side. |
| 16 | How do you handle background talk? | The acoustic threshold and confirmation window reject short noises. Competing speech still produces false interruptions in the digital controls. |
| 17 | How does intent extraction work? | Deterministic multilingual patterns and slot extraction map supported phrases to a constrained tool intent. |
| 18 | Why distinguish station, airport and city IDs? | One city can map to multiple terminals or airports. The transport mode helps disambiguate and invalid cross-mode identifiers are rejected. |
| 19 | What does RapidFuzz add? | Fast lexical candidates for spelling variants. Context scores and abstention constrain the final selection. |
| 20 | How do you handle a correction? | Merge recognized updates into typed dialogue state, invalidate prior offers and validate the new request. |
| 21 | Why represent fare in paise? | Integer arithmetic keeps comparisons and refunds exact and makes speech formatting predictable. |
| 22 | When does the hosted planner run? | Only on eligible general travel questions. It returns a constrained topic, and the renderer owns final text. |
| 23 | Why use a deterministic renderer for search? | It grounds route, service, time, fare and availability in a validated tool result and keeps the simulated-data disclosure explicit. |
| 24 | When can eSpeak take over? | After a primary synthesis failure before any audio has been emitted. Once playback starts, the same turn avoids restarting with a second voice. |
| 25 | What wins came from TTS preconnection? | Direct first PCM improved from 423 to 155 ms at the median. Cloud onset was variable, so preconnection is opt-in. |
| 26 | Why leave speculation off? | It reused nine of fourteen issued drafts per simulated latency condition but provided negligible gain with the current mock tools. |
| 27 | How do you score Hindi and Hinglish ASR? | Report raw, normalized and script-aligned WER and CER by cohort, with task-specific entity and number checks separately. |
| 28 | Why is the Phase 8 task score lower than grounding? | Grounding tests receive validated inputs. End-to-end scoring requires correct recognition, extraction, tools, reply and audio under the same scenario. |
| 29 | What would you improve first? | Collect consented natural travel utterances, label why provider finals are late and add pronunciation and acoustic-device test coverage before tuning. |
| 30 | What happens if provider credit runs out during an interview? | The app shows the billing status. Use the clearly labeled replay route to demonstrate previous verified events and results. |

[Demo checklist](final_evaluation.md#demo-checklist)

## Live data mode

The validated dispatcher can now use Aviationstack for tracking and schedules and RailRadar for railway timetables. Explain that a scheduled service is useful evidence about a route and time while pricing, capacity and booking are separate capabilities. The checked RailRadar subscription restricted fare and seats. Use typed input to demonstrate the same journey and correction pipeline when speech is inconvenient, and recorded replay when services are unavailable. [Provider contracts, capability observations and demo commands](real_travel_integration.md)
