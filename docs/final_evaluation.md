# Final evaluation and demo

## Configuration

The prototype runs LiveKit and WebRTC with browser AEC, noise suppression and AGC, SoXR 16 kHz mono, Silero, and Sarvam Saaras v4 realtime. The ASR policy uses automatic language, codemix finals, fast partials, 100 ms packets, bounded startup buffering, provider-default VAD and fixed 600 ms conversational endpointing with an 1,800 ms transcript deadline. RapidFuzz and context rank entities. Typed dialogue and validated simulated tools supply grounded response rendering. Gemini 2.5 Flash-Lite via OpenRouter is optional for general questions. Bulbul v4 Flash streams output PCM, and eSpeak supplies local fallback. Generation checks cancel stale tasks and playback.

Backend RNNoise, static keyterms, phonetic ranking, semantic endpointing, speculation and TTS preconnection remain off by default. The checkpoint before this phase was `57f2bb4`. Existing artifacts remain intact.

## Reliability investigation

Three Phase 7 baseline failures followed late final delivery and a partial or incomplete commitment. The 800 ms arm had one playback error after audio onset and a failed correction. The longer wait and preconnect arm still saw a Hindi final miss its deadline. Its barge-in case finalized an incomplete origin and produced a short clarification without the expected interruption. The isolated preconnect arm saw a late final in its clarification case. No phase 7 failed case had sufficient evidence to blame dropped transport frames or an ASR connection timeout. No reliable evidence established an incorrect generation transition or duplicate commitment.

The travel path now waits for evidence when a provider final ends mid-route, then asks for repetition at the existing deadline. Substantive voiced activity with no usable transcript gets one repeat prompt and no tool dispatch. Brief non-speech candidates can retire without speaking. Late provider events remain bounded by the retired transcript floor. Billing errors are identified for both handshake and in-stream 402 codes in the browser. Phase 8 unit tests cover missing evidence, a truncated provider final and preservation of the preceding route without dispatch.

## Frozen evaluation

The manifest was committed in `ce1b2b4` before execution. Labels were scored without tuning the system on these outcomes. Independent here means frozen and unseen during development. Some conversations start from a route tested elsewhere in the new text set and then introduce a correction. Cases are not a statistical sample of users.

| Suite | Cases | Result |
| --- | ---: | ---: |
| Original synthetic ASR | 48 | 38.21% normalized WER |
| Independent ASR | 100 | 5.59% human English, 20.30% human Hindi, 48.02% human Hinglish, 12.13% independent synthetic WER |
| Turn-taking | 52 | 28 event traces, 12 human Hindi replays and 12 digital interruption controls |
| Travel intelligence | 180 | Historical first pass and supervised replay retained |
| Response grounding | 42 | 42/42 with 17/17 numeric speech checks |
| Frozen final travel requests | 30 | 21/30 |
| Frozen final multi-turn conversations | 20 | 13/20 |
| Frozen final challenge cases | 18 | 16/18 |
| Frozen final synthetic Cloud | 10 | 2/10 across 12 turns |

The inventory is 500 heterogeneous cases. No aggregated accuracy or claim of 500 audio tests follows from that total. Benchmark repetitions and the interview replay are excluded. The new challenges include invalid PNR, no availability, ambiguous cities, missing fields, unsupported requests and injected timeout, rate limit, malformed response and stale generation. [Frozen references](../evaluation/final/holdout-v1.json) · [Per-case text result](../evaluation/results/phase8-text.json)

### End-to-end Cloud

The task success criterion required matching every annotated intent, slot and tool action, verified simulated inventory or the expected clarification, the expected playback lifecycle and non-silent decoded browser audio. The barge-in scenario additionally required a single cancellation without further PCM submission for the retired generation. ASR, TTS and LiveKit completed enough work to produce decoded audio in all twelve turns. Recordings were synthesized English, Hindi and Hinglish through Chrome. Device-level AEC, NS and AGC were disabled in this synthetic run for controlled capture. These tests do not establish performance for physical microphones, speakers or human conversation.

| Measure | Result |
| --- | ---: |
| End-to-end task | 2/10 |
| Search scenario success | 1/7 |
| Clarification scenario success | 1/3 |
| Annotated effective intent | 7/12 |
| Critical origin or destination slot | 7/21 |
| Labeled passenger count | 2/4 |
| Expected clarification slot | 1/3 |
| Expected tool selection or no dispatch | 4/12 |
| Visible response produced | 12/12 |
| TTS lifecycle, including expected interruption | 12/12 |
| Browser audio decoded | 12/12 |
| Visible offer and clarification grounding screen | 12/12 |
| Cancellation behavior | 1/1 interruption |

The grounding screen checks visible simulated disclosure, service number and fare against the validated offer, or that a clarification contains no fare/service claim. It is narrower than the 42-case grounding suite. It does not check the audible words or assert that a spoken reply satisfies the task. Failures included replacement words in ASR, missing or late finals, unresolved route entities and corrections without a usable earlier route. Six turns committed a partial and asked the user to repeat. The successful interruption stopped the old generation, but the scenario failed its travel-task checks.

Successful browser onset was 2.71 s P50 and 2.85 s P95 across two turns. Cases with audio but failed task checks had 3.77 s P50 and 5.32 s P95 across ten turns. Successful-turn TTS first PCM was 470 ms P50. The historical 2.45 s baseline is from another run. Sarvam's single probe verified ASR and Bulbul TTS before this run. Provider-reported 142.31 ASR seconds across ten sessions imply about ₹1.16 at list price. The 838 rendered characters imply about ₹1.68 before inter-part spaces, fixture synthesis, probe, replay and GST. No planner usage was required in the independent Cloud holdout. [Cloud results and usage](../evaluation/results/phase8-cloud.json) · [Historical baseline](latency_optimization.md) · [Sarvam pricing](https://docs.sarvam.ai/api/getting-started/pricing)

## Demo checklist

From the repository root, run the probe once, then start the live demo. The probe uses synthetic input and the configured key. If it reports a 402, use the offline replay instead of repeating paid calls.

```sh
.venv/bin/python -m evaluation.final_evaluation --probe
.venv/bin/python -m transport.server --voice-agent
```

1. Open the [live demo](http://127.0.0.1:8080/). Click **Connect**, allow the microphone, and wait for **Listening**. Verify the microphone meter moves and **Mute** stops input.
2. Say “Find flights from Pune Airport to Delhi Airport tomorrow.” Check that the date, route and simulated disclosure match the returned card. Listen on speakers or headphones and note any gaps.
3. Say “Actually, three passengers, please.” Verify the route and date carry across and the passenger count changes. If the recognizer misses critical information, repeat the complete request.
4. Disconnect and reconnect. Say “Find flights to Delhi Airport tomorrow.” Expect a request for the origin and no search card.
5. Start the Pune-to-Delhi request again and speak a correction during playback. Verify that the first audio stops and that the new turn appears. Inspect the generation and interruption fields in **Engineering diagnostics**. The audible stop and physical echo behavior are manual checks.
6. Open the [evaluation dashboard](http://127.0.0.1:8080/evaluation) and inspect the cohort and failure tables.
7. For a credential-free demo, stop the live server if it is running, then run the command below. Select a scenario and use **Next turn** to show the saved text and events. There is no microphone capture or sound in replay.

```sh
.venv/bin/python -m transport.server --replay
```

[Recorded demo](http://127.0.0.1:8080/replay)

### Demo verification results

Headless Chrome displayed all seven dashboard sections at a 390 px mobile viewport. It stepped through the archived first response and showed saved turn events, and verified the live interface and collapsed diagnostics. The additional live recheck used three previously inspected Phase 6 prompts. It decoded all five response turns and the barge-in stopped the old generation. It passed zero of three strict full-scenario checks because clarification and correction turns did not match the expected ASR-dependent result. Use the archived replay when a deterministic interview demonstration is needed. [Recheck traces](../evaluation/results/phase8-demo-cloud.json) · [Browser smoke record](../evaluation/results/phase8-delivery.json)

## Reproduce and verify

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.final_evaluation --output /tmp/voice-a-final-text.json
.venv/bin/python -m evaluation.final_evaluation --cloud --output /tmp/voice-a-final-cloud.json
.venv/bin/python -m evaluation.voice_integration --recover-transcript --case correction --case missing-origin --case barge-in --output /tmp/voice-a-demo-cloud.json
```

The regression run passed 95 Python and 5 JavaScript tests. The last two commands require paid providers, headless Chrome, eSpeak and the local model. Physical microphone capture, speaker playback, echo-only acoustic performance and audible barge-in cutoffs were outside this run.
