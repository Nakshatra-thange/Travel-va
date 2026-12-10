# Phase 7 latency optimization and reliability

## Provider status and reference

On December 10, 2026, Sarvam ASR first returned the earlier 402 credit-exhaustion error. After the requested recheck, a single 100 ms silence packet produced a clean session close. Subsequent LiveKit Cloud runs transcribed synthetic speech, and direct Bulbul tests returned PCM. No billing action was needed for these successful runs. The adapter treats future 402 responses as non-retryable. Hosted TTS remembers the failure per room and can still use the existing eSpeak fallback before any primary audio is emitted. [Sarvam billing error behavior](https://docs.sarvam.ai/api/getting-started/pricing#exhausted-credits-402)

The Phase 6 checkpoint is `e5f1949`. Its six Cloud scenarios passed, with a 2,445 ms median from synthetic fixture speech end to first decoded browser PCM. The archived median endpointing and TTS startup values were 1,520 and 337 ms. That historical trace and grounding suite remain intact. [Phase 6 measurements](../evaluation/results/phase6-cloud-summary.json)

## Critical path and endpointing

The three largest measured stages were waiting for the ASR final, the optional hosted planner and TTS startup. On the four successful baseline turns, the median observed speech-end-to-commit was 1,424 ms and final receipt to commitment was 0.23 ms. In the experimental arm, median local submission of the packet containing the speech end to commitment was 1,262 ms. Local ASR socket submission took about 0.29 ms at the median in both instrumented experimental runs. This timing includes local send completion and supplies no independent measurement of network transit or remote inference. Queue wait includes startup pacing and varied between arms. Median local first PCM to published LiveKit track was 59–68 ms across the arms. The two successful hosted planner calls took 1,523 and 1,724 ms, with first tokens at 1,293 and 1,503 ms. Deterministic rendering was below 1 ms at the local median.

The 600 ms silence and provider finalization already overlap. Phase 6 committed 0.35 ms after the final at the median, and the fresh arms observed 0.17–0.24 ms. The 100 ms ASR packet size, startup buffering, language settings and ASR model remain frozen. The provider documents configurable server VAD silence with a 1,000 ms default. Its manual speech-end and flush events require manual endpointing, so the application leaves synthesis-independent ASR finalization in server VAD mode and sends the existing end directive on disconnect. [Sarvam realtime ASR protocol](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming)

The bounded 1,800 ms wait committed partials on three of six fresh baseline scenarios. Those turns produced clarification or fallback instead of the expected result. A 2,400 ms wait allowed the correction scenario to complete, but the Hindi scenario still committed a partial. That Hindi final arrived about 7 seconds after the bounded clarification commit. The barge-in fixture in that arm finalized to an incomplete route and produced a short clarification, so it failed the interruption scenario. The 800 ms arm passed Hindi and the hosted baggage question, but correction still failed and one English response ended with a playback error. These are observations from separate timing-sensitive runs. Different provider finalization and fixture synthesis prevent attributing the differences solely to the configuration flags.

The endpointing replay kept the same 28 labeled Phase 4 synthetic traces and fixed 600 ms local rule. It modeled provider segmentation using each silence setting plus a constant 500 ms post-VAD delay. That assumption is illustrative and identical between arms.

| Modeled provider silence | HOLD false cutoffs | EOT F1 | Missed EOT | Commit P50 / P95 |
| --- | ---: | ---: | ---: | ---: |
| 1,000 ms | 0/18 | 1.000 | 0/24 | 1,504 / 1,504 ms |
| 800 ms | 1/18 | 0.980 | 0/24 | 1,312 / 1,312 ms |

The simulated 192 ms median saving came with a false cutoff at 5.6%. That loss and the mixed Cloud outcomes leave the provider VAD override off. The default 1,800 ms transcript timeout also remains unchanged. Timing spans overlap and are never added across the sample, server and browser clocks.

## Speculation and deterministic response path

The evaluator ran the same 20 scenarios in each arm with searches, changed constraints, clarification, PNR, refund, a multi-turn passenger correction, fallback and generation cancellation. With a fixed 300 ms partial lead, 14 drafts issued per latency setting. Nine were reused and five were wasted. Three fingerprint changes dispatched the final corrected request, one draft remained unused and one was cancelled without publishing. All 19 committed results in every arm matched the baseline speech and typed arguments. PNR and refund cases never issued speculative work. The regression suite also retired drafts on partial revision and room close and verified that an older interruption could not cancel a newer draft.

| Injected mock API delay | Commit-to-result P50, off / on | P50 savings on hits |
| --- | ---: | ---: |
| 0 ms | 7.23 / 7.45 ms | −0.31 ms |
| 200 ms | 208.12 / 6.88 ms | 204 ms |
| 400 ms | 406.56 / 105.83 ms | 302 ms |
| 800 ms | 806.60 / 506.02 ms | 302 ms |

The sleeps simulate network API latency. The tools remain local and no Ixigo API was called. The benchmark process used 0.38 CPU seconds over 13.31 wall seconds and peaked at 64.9 MiB RSS. This represents the local Python evaluator, excluding Chrome and LiveKit. The savings do not justify enabling speculation for the current mock. The deterministic path preserved 42/42 grounding cases and 17/17 numeric speech checks with zero unsupported claims. Hosted planning remains limited to eligible general travel questions, and failures keep the existing deterministic fallback. [Matched cases and result pairs](../evaluation/results/phase7-local.json)

## TTS and playback

Direct Sarvam timing used three fixed prompts with complete numeric expressions in all three socket modes. First PCM request medians were 423 ms cold, 155 ms preconnected and 126 ms on a reused socket. Three samples per mode are insufficient for a stable tail estimate. Preconnection setup is recorded separately from per-request time and can overlap room startup. Direct runs drain PCM immediately. Integrated synthesis completion includes local playback backpressure and must be interpreted separately. Existing text parts are sent promptly before the flush, preserving complete numbers. [Direct timing and PCM lengths](../evaluation/results/phase7-tts.json)

The playback path now slices complete PCM frames directly and carries only an incomplete frame between chunks. It preserves the 40 ms source queue and begins track publication on first audio. Local eSpeak WAV decoding and resampling run off the event loop. The regression suite confirmed twelve interruptions with queue clearance, exactly one frame submitted before each mocked cancellation and no later frame from the retired generation. Cloud confirmation was 160 ms on the successful baseline and 800 ms provider VAD barge-in cases. Server queue clearance was about 0.15 ms and 0.05 ms, respectively. Chrome confirmed decoded PCM and a resumed response in those cases. Audible cutoff and physical echo rejection were outside this measurement. Observed browser PCM onset and RMS cannot establish gap-free playback throughout every utterance. [Sarvam TTS WebSocket](https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/streaming-api/web-socket)

## Cloud comparison and selected configuration

Each row reports timing for passing scenarios only. The passing cases differ across the four runs. The Phase 6 fixture set generated five English cases with eSpeak and one Hindi-English case with hosted Bulbul. The Hindi-English fixture was synthesized again per run. These results cover six distinct scenarios and 21 Cloud executions, plus the 20 distinct local cases. They do not establish performance on natural speakers or a large live sample.

| Cloud arm | Passed | Successful turns | EOT P50 / P95 | TTS first PCM P50 / P95 | Browser decoded P50 / P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Phase 7 fresh baseline | 3/6 | 4 | 1,424 / 1,522 ms | 467 / 1,534 ms | 2,566 / 3,772 ms |
| 800 ms provider VAD with speculation | 4/6 | 5 | 1,344 / 1,555 ms | 435 / 706 ms | 2,445 / 4,351 ms |
| 2,400 ms transcript timeout with preconnect | 4/6 | 5 | 1,440 / 1,645 ms | 171 / 193 ms | 2,195 / 3,707 ms |
| Preconnect only | 2/3 | 3 | 1,536 / 1,594 ms | 214 / 2,022 ms | 2,739 / 6,350 ms |

The isolated preconnect arm shared two passing cases and three successful turns with the fresh baseline. Median TTS startup fell from 449 to 214 ms, while browser onset rose from 2,476 to 2,739 ms. The preconnect-only arm had a late ASR final in its clarification case. Across all four arms, zero scenarios passed every comparison. Pairwise Cloud results are too small and variable to establish a robust end-to-end gain or the 1.5–2 second target. The archived 2,445 ms reference stays the performance baseline. Cloud captures ran locally in headless Chrome and do not include a matched whole-system CPU or memory benchmark, a sustained-load test, or a physical microphone trial. [Cloud summary and matched pairs](../evaluation/results/phase7-cloud-summary.json)

Keep the prototype on Sarvam Saaras v4 realtime, automatic language, codemix finals, fast partials, 100 ms packets and 16 kHz mono PCM16 through SoXR, with backend RNNoise and keyterms off. Use provider-default VAD, fixed 600 ms conversational silence and the default 1,800 ms bounded transcript wait. Keep existing barge-in thresholds, deterministic rendering and room-local TTS reuse. The server offers `--experimental-asr-vad-ms 800`, `--turn-timeout-ms 2400`, `--preconnect-tts` and `--speculate-search` as explicit experiments. No experiment becomes the default.

Reported Cloud ASR usage covered 374 seconds across 17 sessions with usage records, estimated at ₹3.05 at the published pay-as-you-go rate. Recorded response text totaled about 4,401 characters, roughly ₹8.80 at list price before spaces and excluding the separate direct TTS and fixture-generation requests. Missing usage and final account charges remain unknown. The two hosted planner calls each reported US$0.0000087. Prices exclude GST. [Sarvam published pricing](https://docs.sarvam.ai/api/getting-started/pricing)

The final regression run passed 92 Python and 5 JavaScript tests. Cloud execution artifacts retain failures. [Fresh baseline](../evaluation/results/phase7-cloud-baseline.json) · [800 ms experiment](../evaluation/results/phase7-cloud-experimental.json) · [Longer timeout and preconnect](../evaluation/results/phase7-cloud-reliability.json) · [Preconnect only](../evaluation/results/phase7-cloud-preconnect.json)

## Reproduce

Run from the repository root with the existing virtual environment and installed browser SDK. The local benchmark and regressions need no provider credentials. Cloud commands use headless Chrome, eSpeak NG, the project model files and the existing provider credentials. They submit only synthetic speech and may incur API charges.

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.latency_benchmark
.venv/bin/python -m evaluation.voice_integration --output evaluation/results/phase7-cloud-baseline.json
.venv/bin/python -m evaluation.voice_integration --asr-vad-ms 800 --speculate-search --output evaluation/results/phase7-cloud-experimental.json
.venv/bin/python -m evaluation.voice_integration --turn-timeout-ms 2400 --preconnect-tts --output evaluation/results/phase7-cloud-reliability.json
.venv/bin/python -m evaluation.voice_integration --preconnect-tts --case english-flight --case missing-origin --case barge-in --output evaluation/results/phase7-cloud-preconnect.json
.venv/bin/python -m evaluation.latency_summary
.venv/bin/python -m evaluation.tts_latency
.venv/bin/python -m transport.server --voice-agent
```

A Cloud command exits nonzero on any failed scenario and still writes the case results. The current runner also requires playback to finish successfully or retire as interrupted for the specified barge-in. The aggregate checks this status on earlier Phase 7 traces as well.
