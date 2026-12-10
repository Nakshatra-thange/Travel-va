# Phase 1 measurements

The server appends JSONL to `metrics/transport.jsonl`. Rows include a UTC timestamp and server monotonic timestamp with a room identifier when applicable. Browser events report durations measured with `performance.now()`. PCM stays in memory.

| Event | Measurement |
| --- | --- |
| `backend_connected`, `browser_connected` | Local duration of the respective SDK connect call. Endpoint provisioning, the microphone prompt, and publishing have separate timing. |
| `first_frame` | Local elapsed backend time from the start of the frame consumer to its first decoded frame. |
| `frame` | Backend frame observation time, actual PCM sample rate, channels, samples per channel, duration, and time since the previous observed frame. |
| `frame_rate` | Frames per second over successive local windows of roughly one second. |
| `browser_capture` | Requested echo cancellation and noise suppression, plus reported capture rate, channels, echo cancellation, noise suppression, and automatic gain control. Missing settings are omitted from telemetry. |
| `browser_webrtc` | Outbound codec MIME type, RTP clock rate and channels, and transport or RTCP statistics when reported. RTT comes from the remote-inbound RTP report when present, otherwise from the selected ICE pair. |
| `backend_webrtc` | SDK codec, inbound RTP, remote-outbound RTP, and candidate-pair statistics where available. Fields and counters come from the SDK report. |
| Reconnect and disconnect events | Browser and backend SDK notifications. |
| `process` | CPU time over wall time as a percentage of one core, plus peak process RSS in bytes, sampled every five seconds. |

RTP codec channels can describe a codec capability. Use capture settings and PCM frame metadata to inspect actual channel layout at each interface. Jitter and RTT describe WebRTC transport and can be missing. Packet loss is a cumulative statistic. For interval loss, compare counters within one uninterrupted stream and reset the baseline when the stream or report changes.

Frame timing includes SDK delivery, local scheduling, and any consumer backlog. RTT measures a round trip to a WebRTC peer or ICE endpoint. Measuring one-way microphone-to-backend or acoustic round-trip latency would require a suitable reference signal and synchronized or correlated endpoints.

The receive queue can drop old buffered frames under load. WebRTC packet counters describe the network path, while `metrics_dropped` counts telemetry rows discarded when the writer queue fills. Files grow until rotated or removed locally.

Reference: [LiveKit WebRTC transport statistics](https://docs.livekit.io/robotics/media/performance/stats/).

## Phase 1 browser-default enhanced audio baseline (December 9, 2026)

Phase 2 Step 0 used native ARM64 Python 3.12.12 in the existing virtual environment. All six Python and two JavaScript tests passed. The dependency check found no conflicts, and the installed JavaScript SDK was LiveKit 2.26.2. No transport code changed.

| Measurement | Synthetic Cloud session | Browser microphone session |
| --- | ---: | ---: |
| Decoded PCM frames | 631 | 4,152 |
| PCM format | 48 kHz mono, 10 ms | 48 kHz mono, 10 ms |
| Median frame rate | 100.02 frames/s | 99.97 frames/s |
| Median frame interarrival | 9.98 ms | 9.92 ms |
| Process CPU | 26.15% in one sample | 17.27% median across eight samples |
| Peak process RSS | 87.38 MiB | 66.42 MiB |

The initial synthetic check timed out while waiting for the return tone. A separate retry detected decoded non-silent PCM on the server's only published track, confirmed Opus, and recorded no transport errors or dropped telemetry. Backend connect and subscription-to-first-frame times on that retry were 982.02 ms and 9.62 ms. The synthetic publisher shared the process with the receiver, so its resource sample includes both.

In the browser session, the browser reported 48 kHz mono capture, with echo cancellation, noise suppression, and automatic gain control enabled. It reported Opus, zero packets lost at the observed snapshot, 0.333 ms jitter, and 59.082 ms RTT. The backend recorded microphone PCM and logged successful tone transmission. Process-only rows with `room: null` had preceded this session and represented periodic server sampling. No one-way latency was measured.

The user verified the physical microphone meter and audible one-second return tone. Blocking the site's microphone permission produced the expected denial message on manual retry. An isolated headless Chrome profile also reproduced the denial message and confirmed the page returned to Disconnected with Connect enabled.

## Phase 2 Step 1 — Browser echo cancellation

On December 9, 2026, an isolated Chrome profile using a synthetic microphone connected and published Opus in both modes. Remote HTML audio reported a playback event in each test. Capture was reported as 48 kHz mono in both sessions. This exercised browser capture configuration and media transport without a physical speaker-to-microphone path.

| AEC requested | AEC reported | Noise suppression reported | AGC reported | Packets sent at observed snapshot |
| --- | --- | --- | --- | ---: |
| On | On | On | On | 230 |
| Off | Off | On | On | 250 |

All six Python tests and three JavaScript tests passed. The Python dependency check passed. The browser check exercised the edited frontend with the already-running Phase 1 test-tone server. A separate HTTP regression test on the updated backend verified that it preserves the requested and reported AEC settings independently.

Three additional synthetic Cloud round trips used fresh rooms and decoded a non-silent return tone on every run. The browser was outside this separate transport-only test. Each run observed Opus and 48 kHz mono PCM with 10 ms frames. The prior baseline timeout remains recorded above.

| Run | Frames | Median interarrival | Backend connect | Subscription to first frame | CPU sample | Peak RSS | Return tone |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 632 | 9.99 ms | 775.66 ms | 7.81 ms | 30.13% | 90.14 MiB | Decoded |
| 2 | 626 | 9.99 ms | 619.65 ms | 10.27 ms | 31.02% | 98.50 MiB | Decoded |
| 3 | 631 | 10.03 ms | 575.38 ms | 0.89 ms | 28.17% | 100.17 MiB | Decoded |

The Cloud harness hosted the publisher and receiver in one Python process per run. Its CPU and peak RSS cover both participants and provide no estimate of browser AEC cost. Three successful runs did not establish a long-run timeout rate.

The speaker comparison in the README is qualitative. The browser meter measures the combined captured signal during double-talk. Quantitative residual echo and ERLE require aligned playback and microphone signals, an echo-only interval, and comparable acoustic conditions. No such reference recording was available, so neither was measured. The underlying browser algorithm was unverified.

Physical echo-only and double-talk results were still pending at the end of this verification run. The prior Phase 1 listening check confirmed the physical playback path with the browser enhancements enabled.

## Phase 2 Step 2 — Browser noise suppression

On December 9, 2026, the unchanged suite passed before editing (six Python and three JavaScript tests). After the change, all six Python and four JavaScript tests passed, and the Python dependency check passed. The HTTP integration test verified that requested and reported noise suppression are logged as independent fields.

An isolated Chrome profile used the same synthetic microphone for two successive sessions against the updated backend. AEC and AGC were requested and reported on throughout. The app started remote audio playback and restored the microphone meter after mute/unmute in both modes. Both sessions negotiated Opus and produced 48 kHz mono PCM in 10 ms frames. Each uninterrupted analysis window contained 1,200 frames, and each of the first 12 rate windows exceeded 90 frames/s. Network and scheduling gaps remain visible in interarrival timing.

| Browser session | NS requested / reported | Total PCM frames | Median frames/s | Median frame interarrival | Maximum frame interarrival | Backend CPU | Peak backend RSS |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Phase 1 physical microphone baseline | On / On | 4,152 | 99.97 | 9.92 ms | — | 17.27% | 66.42 MiB |
| Step 2 synthetic microphone, NS on | On / On | 1,326 | 99.99 | 9.94 ms | 47.99 ms | 14.15% | 69.06 MiB |
| Step 2 synthetic microphone, NS off | Off / Off | 1,323 | 100.00 | 9.90 ms | 56.80 ms | 13.09% | 69.69 MiB |

Phase 1 CPU is the median of eight samples. Step 2 used one complete five-second sample per mode inside the steady frame window, with the browser in a separate process. Peak RSS is cumulative for the Python process across the two Step 2 sessions. These values characterize the test backend and cannot isolate browser noise suppression cost. The last sampled browser RTCP feedback showed cumulative packet loss counters of 102 with suppression on and 6 with suppression off. The short sessions used different network trajectories, so those counters do not establish a causal effect of suppression. RTP packet counters and decoded PCM cadence describe different parts of the transport.

A separate synthetic Cloud round trip decoded the return tone and delivered 631 Opus-backed PCM frames at 100.03 frames/s median and 9.97 ms median interarrival. The comparable Phase 1 synthetic retry delivered 631 frames at 100.02 frames/s and 9.98 ms. The joint publisher/receiver process sampled 32.36% CPU and 88.94 MiB peak RSS in Step 2, compared with 26.15% and 87.38 MiB in Phase 1. No transport errors or dropped telemetry were logged in the Step 2 checks. These short observations are insufficient to characterize resource changes reliably.

The synthetic input verified capture settings and transport. It was not a controlled noisy-speech fixture, and the physical fan, keyboard, and background-speech checks were not run. SNR, SI-SDR, audible noise reduction, and speech distortion remain unmeasured. Physical echo-only and double-talk verification from Step 1 also remains pending. Downstream WER and entity recognition comparisons are deferred until those components exist. See the README for the local listening procedure.

## Phase 2 Step 3 — RNNoise

The pinned MacPorts build of Xiph RNNoise 0.2 loaded as a native ARM64 dylib. Its only linked system dependency is libSystem. Four new tests covered PCM size and format, sample scaling and saturation, silence, clean and noisy speech, stream isolation, and cleanup. An early standalone timing run processed 3,424 frames of a development speech fixture with P50/P95/P99 of 0.079/0.088/0.102 ms and RTF 0.0082. This tight offline loop used about one core while active and reached 40.83 MiB peak RSS. The final benchmark below uses the shared LibriSpeech fixtures.

RNNoise Cloud smoke passed with 628 PCM frames, Opus, and a decoded return tone. The median rate was 100.02 frames/s and median interarrival was 9.87 ms. All 10 Python and 4 JavaScript tests passed.

## Phase 2 Step 4 — Browser AGC and PCM levels

All 12 Python and 5 JavaScript tests passed (previously 10 and 4). Isolated Chrome reported AGC matching the requested value in both modes, with AEC and WebRTC NS on. Each run published Opus, played remote audio, and passed mute/unmute. The first browser attempt missed a backend frame-window threshold with AGC off. The retry passed the same threshold in both modes and produced at least 12 input-level summaries in each, with 1,372 frames at 100.01 frames/s median when on and 1,309 at 99.98 when off. Median interarrival was 9.90/9.97 ms respectively. One 105.35 ms interarrival gap was observed with AGC off, so the run does not establish gap-free network delivery or identify its cause.

Level-calculation tests cover silence, quiet samples, full-scale clipping and known RMS/peak. Chrome verified configuration and transport. Physical quiet/loud gain behavior was not measured, and AGC2 was not identified.

## Phase 2 Step 5 — Streaming SoXR

All 17 Python and 5 JavaScript tests passed (previously 12 and 5). The native Python-SoXR 1.2.0 wheel reported libsoxr 0.1.3-28-g88eeb1a. The LQ preset preserved 440 Hz and 3 kHz test-tone amplitude and rejected the 10 kHz test tone to below 0.003 of input RMS. Chunked speech matched continuous conversion within two PCM16 quantization units. A two-minute test verified sample accounting and stream reset.

A separate 100-second speech smoke yielded exactly 1,600,000 samples at 16 kHz, including 100 final samples flushed at EOF. Call timing P50/P95/P99 was 0.0033/0.0045/0.0053 ms, with processing-only RTF 0.00032. First PCM appeared on the third 10 ms input frame. The reported internally pending output corresponded to 11.25 ms median and 20 ms maximum at the sampled frame boundaries. The impulse peak aligned to the expected output sample after draining. Availability delay, filter alignment and CPU call duration are distinct.

## Phase 2 Step 6 — Integrated pipeline

All 21 Python and 5 JavaScript tests passed (previously 17 and 5). A synthetic Cloud call decoded the return tone and fed the callback 100,960 contiguous 16 kHz samples from 631 incoming 10 ms PCM frames, including the final drain. The callback sample count matched the pipeline shutdown event. Median frame rate and interarrival were 100.03 frames/s and 9.99 ms. No transport or preprocessing errors were logged.

New preprocessing events report input signal levels, selected settings and output rate, windowed P50/P95/P99 worker compute time by stage, SoXR pending output, and final input/output sample counts. Worker compute excludes thread dispatch and downstream callback time. The eight-frame SDK buffer has no public occupancy or overwrite counters. The application admits at most one in-flight job per track and has no frame job queue. Whole-session sample accounting detects processing losses among frames handed to the pipeline, and cannot identify every upstream frame loss.

## Phase 2 final regression and benchmark

The offline benchmark reuses nine deterministic LibriSpeech-derived fixtures for all configurations. Each mode processed 10,800 frames (108 seconds) and delivered exactly 1,728,000 samples at 16 kHz after draining. Configurations A and D bypass noise suppression. Configuration B requests browser suppression, which is outside this offline test. Configuration C runs native RNNoise. The browser was tested separately through LiveKit Cloud.

| Configuration | Backend P50 / P95 / P99 (ms) | Wall RTF |
| --- | ---: | ---: |
| A · AEC and AGC on, NS off | 0.0093 / 0.0114 / 0.0222 | 0.00121 |
| B · AEC and AGC on, WebRTC NS | 0.0093 / 0.0110 / 0.0171 | 0.00096 |
| C · AEC and AGC on, RNNoise | 0.0947 / 0.1077 / 0.1388 | 0.00992 |
| D · AEC, AGC and NS off | 0.0088 / 0.0101 / 0.0150 | 0.00089 |

C's RNNoise-only P50/P95/P99 was 0.0854/0.0960/0.1184 ms. Across configurations, resampler P95 was 0.0046–0.0054 ms and offline peak RSS was 54.2–56.0 MiB. This was an unpaced benchmark, so actively running one core is expected. The RTF divides elapsed wall time by audio duration. Browser processing overhead is outside these measurements.

The first final browser matrix uncovered a faulty browser-side test assumption in D. Chrome's fake microphone reported 44.1 kHz stereo with native enhancements off. The test now distinguishes browser capture from both the Opus RTP clock and the strict 48 kHz mono backend PCM contract. The standalone D rerun passed, including the pinned SDK's signaling-reconnect simulation. The MacPorts origin mirror's TLS validation failed during initial dependency acquisition. The primary MacPorts endpoint supplied the pinned, locally verified ARM64 archive.

All four final Chrome configurations passed capture configuration, Opus, mute/unmute, remote playback, session changes, and output accounting. D also recovered from the LiveKit SDK signaling-reconnect simulation. Browser PCM in D reported 44.1 kHz stereo. Every session delivered decoded 48 kHz mono PCM in 10 ms frames to Python and emitted 16 kHz mono PCM16 from the pipeline.

| Run | Received frames | Median frames/s | Median / max interarrival (ms) | Median CPU (% of one core) | Peak RSS (MiB) | Output samples |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Phase 1 physical enhanced baseline | 4,152 | 99.97 | 9.92 / — | 17.27 | 66.42 | — |
| A | 1,326 | 99.95 | 9.99 / 30.96 | 13.91 | 89.97 | 212,160 |
| B | 1,336 | 99.99 | 9.94 / 18.21 | 14.16 | 89.97 | 213,760 |
| C | 6,399 | 99.99 | 9.97 / 107.93 | 16.95 | 89.97 | 1,023,840 |
| D | 2,054 | 99.98 | 9.96 / 26.15 | 18.57 | 89.97 | 328,640 |

C sustained 64 seconds of media and the backend process high-water RSS stayed at 89.97 MiB over its sampled window. RSS is the high-water mark of a single Python server and test controller across configurations. The bounded application handoff produced every expected sample from observed input frames, including at shutdown. Browser RTP diagnostics reported loss in some sessions and C had a 107.93 ms maximum delivery gap. SDK queue depth and drop counts are unavailable, so this result does not establish lossless network delivery or rule out long-duration leaks. The worst observed preprocessing-window P95 was 1.452 ms. The application limits in-flight processing to one frame per track.

The final independent Python-to-Python Cloud smoke decoded the tone, received 628 frames, emitted 100,480 samples, and had 9.99 ms median interarrival. The original Phase 1 synthetic retry had 631 frames and 9.98 ms median interarrival. The final synthetic process sampled 34.14% of one core and 96.12 MiB peak RSS, versus 26.15% and 87.38 MiB in the Phase 1 synthetic retry. These single resource samples describe both Python participants in each run. They cannot isolate the cost of browser capture processing. The first Phase 1 timeout remains in the baseline above.

The final regression run passed 22 Python and 5 JavaScript tests, with clean dependency checks. The machine-readable reports are [offline](../evaluation/results/phase2-offline.json), [Chrome](../evaluation/results/phase2-browser.json), and [Cloud](../evaluation/results/phase2-cloud.json). Physical AEC echo-only and double-talk, physical noise and gain trials, residual echo, ERLE, and comparative acoustic scores remain unevaluated. AEC3 and AGC2 were not identified. No WER, entity recognition, or conversational latency claims were evaluated.

## Phase 3 Step 0 — Delivery and scheduling

The pre-change suite passed 22 Python and five JS tests on a clean checkout. A 24-second bidirectional Cloud run with RNNoise observed 2,386 frames at 99.96 frames/s. Interarrival P50/P95/P99/max were 9.99/12.42/18.21/117.43 ms, with 15/1/1 observations above 20/50/100 ms. The long gap recurred without a corresponding loss in callback sample accounting. Root cause is undetermined because the SDK exposes neither per-frame source timestamps nor overwrite counts. All observed input frames accounted for 381,760 output samples.

First callback output was available 20.48 ms after the first observed input. Maximum worker-wait window P95 was 1.06 ms from scheduling the Python job to entry into its worker. This excludes any wait inside LiveKit before Python observes a frame. Compute windows, pending SoXR samples and transport interarrival are separate measurements. End-to-end microphone capture, network delivery, and browser processing delay remain unmeasured. [Transport measurements](../evaluation/results/phase3-transport.json)

## Phase 3 Steps 1–4 — Local detection and Sarvam

Silero v6.2.1 ONNX on native CPU ONNX Runtime 1.24.4 used 512 samples plus 64 samples of left context and recurrent state. Across 1,125 offline windows, inference P50/P95/P99 was 0.096/0.107/0.122 ms, offline wall RTF 0.0038, and process peak RSS 83.77 MiB. These timings exclude 32 ms frame accumulation. The RNNoise clean-speech correlation peak in Step 0 was at 959 samples (19.98 ms at 48 kHz). This is a fixture-specific alignment estimate. SoXR pending-output measurements remain documented above.

The activity policy uses three qualifying 32 ms windows before start by default, ten low-probability windows to confirm an end, and up to 256 ms of nonduplicated pre-roll before estimated onset. Controlled window tests verify those sample offsets. Labeled natural recordings were unavailable for a missed-onset estimate.

The live Sarvam smoke used 5.5 seconds of the public LibriSpeech fixture. The provider returned partial and final transcripts and a billed audio duration. Provider inference time is unavailable. Deepgram was deferred because its API key is unavailable, and no offline Whisper comparison was configured.

## Phase 3 transcript and benchmark measurement policy

- ASR connect time uses the client monotonic clock from immediately before the WebSocket handshake to successful handshake return.
- First partial uses arrival of the first nonempty, distinct partial minus receipt of the first PCM chunk by the ASR stream. It includes startup, packet assembly, buffering, network, provider endpointing and response time. Partial update interval is the gap between accepted revisions. Empty and duplicate hypotheses are excluded.
- ASR queue wait starts when a complete packet enters the send queue and ends just before its WebSocket send. The packet assembly time is outside this measure. The normal packet is 1,600 samples, or 100 ms.
- Finalization uses receipt of the provider's speech-end event to receipt of that utterance's final transcript. The metric is absent when no provider speech-end event was observed. Provider timestamps are relative to audio sent on that WebSocket connection and are translated to track sample offsets when supplied.
- For WER/CER, fold Unicode compatibility forms and case, preserve Hindi script and word order, fold decimal digit glyphs, and ignore configured punctuation. CER omits spaces and counts Unicode code points. Neither side is transliterated or translated. Spelled-out numbers remain words. Written numeric accuracy measures exact normalized numeric tokens, so a correct number rendered in words can score as a miss. Critical entity error rate is the missing expected-ID rate using an exact alias list. Unexpected station and airport matches are reported separately.
- The 48 travel fixtures are original text rendered offline with eSpeak NG. English uses its Indian English voice. Hindi and Hinglish use the Hindi voice. They measure synthetic fixture recognition only. The public, single-speaker LibriSpeech clip is used separately in provider and VAD smokes. The benchmark's 10 dB noisy variants share identical audio and deterministic Gaussian noise before optional RNNoise. The same WebRTC suppression acoustic comparison still requires browser-path recordings.
- Fixture-relative VAD onset is the first positive window end minus the inserted leading-silence boundary. It includes window accumulation, any internal leading silence in the synthetic clip, and inference-independent signal transformations. It is not a natural-speaker labeling study.

## Phase 3 Step 7 — Synthetic travel benchmark results

The clean run completed 48 distinct cases, with 16 each in English, Hindi and Hinglish. All returned a final without provider errors. Clean WER was **38.21%**, CER **33.49%**, critical entity miss rate **37.93%**, and exact written numeric accuracy **66.67%**. Median first partial was **1,105 ms** from first input, and median provider speech-end to final was **100 ms**. The local 0.5 Silero threshold produced at least one positive window for all 48 cases. Median fixture-relative onset was 64 ms. No natural-speaker onset or missed-onset result is available.

The same nine clips were also evaluated in four matched conditions. Each condition returned nine finals without provider errors.

| Condition | WER | CER | Critical entity misses | Written numeric accuracy | Unexpected critical IDs |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 47.50% | 37.44% | 44.44% | 57.14% | 0 |
| 10 dB noisy | 48.75% | 34.24% | 88.89% | 57.14% | 0 |
| 10 dB noisy, keyterms | 75.00% | 77.59% | 55.56% | 14.29% | 5 |
| 10 dB noisy, RNNoise | 57.50% | 37.93% | 77.78% | 57.14% | 0 |

The keyterm run recovered some expected station and airport IDs while worsening overall error and producing unexpected IDs. This is evidence of over-biasing in this short synthetic sample, so the setting defaults off. The fixed noisy comparisons bypassed browser audio processing. Local preprocessing plus first-hit VAD wall RTF was 0.0047 median for all 48 clean cases and 0.0146 median for the nine RNNoise cases. These values exclude provider time.

The two benchmark runs added 403.13 billed seconds, excluding the nine cached clean reruns and separate smoke tests. This is about ₹3.29 at the published ₹0.49/minute pay-as-you-go rate, before account-specific credits or pricing. [Sarvam rates](https://docs.sarvam.ai/api/getting-started/pricing) · [Matched pilot JSON](../evaluation/results/phase3-perception-pilot.json) · [48-case clean JSON](../evaluation/results/phase3-perception-clean.json)

## Phase 3 Step 8 — Integrated browser and Cloud regression

The final browser run sent a looped public speech fixture through a Chrome MediaStream to LiveKit Cloud with browser enhancements off. It displayed live partials and four finals before disconnect, played the return tone, and received the provider's session-end acknowledgment. The 2,496 received 48 kHz frames yielded exactly 399,360 samples at 16 kHz, all sent to Sarvam and accounted for by 780 complete Silero windows. Both ASR and VAD queue high-water marks were one observed item. There were no recorded sample discontinuities, queue overflows, or provider errors on that run.

LiveKit connect took 628 ms. The Sarvam WebSocket connected in 157 ms, the first displayed-path partial arrived 573 ms after first backend PCM input to ASR, and median observed provider speech-end to final was 83 ms (five observations). Live Silero P95 inference was 0.986 ms. The Python process, which included the browser smoke controller, used 19.91% median CPU relative to one core and 122.84 MiB peak RSS. The short run cannot establish long-session memory behavior. Sarvam reported 24.96 billed seconds. [Live browser measurements](../evaluation/results/phase3-browser.json)

Earlier headless Chrome fake-file trials delivered near-silence, so the test now injects decoded PCM through a test-only MediaStream and leaves the production capture path untouched. One live test disconnected mid-utterance and the provider missed the first five-second drain deadline. The client now has a ten-second finalization deadline and reports a specific timeout. Mock tests cover timeout cleanup. The successful live test disconnected after a completed utterance and verified the provider acknowledgment and local drain. Mid-utterance final delivery is still dependent on the provider.

The separate final transport smoke decoded the return tone, received 630 frames, emitted 100,800 output samples, and had 10.00 ms median interarrival and 100.02 frames/s median. The Phase 2 synthetic regression had 628 frames and 9.99 ms median interarrival. The browser Phase 2 RNNoise run peaked at 89.97 MiB. The Phase 3 browser run with Silero and Sarvam peaked at 122.84 MiB with a different capture fixture and backend suppression mode. A direct resource delta is not attributable to a single component. [Final Cloud regression](../evaluation/results/phase3-regression-cloud.json)

A supplemental quiet trial attenuated the first three travel clips by 24 dB. All three returned a final. WER was 54.17%, CER 36.00%, all three expected IDs were missed, and one of three written numeric targets was correct. It added 16.58 billed seconds. The 48-case clean run, matched pilot, and quiet trial together added 419.71 billed seconds, around ₹3.43 at the published pay-as-you-go rate. [Quiet trial](../evaluation/results/phase3-perception-quiet.json)

Python/JavaScript regression counts progressed from 22/5 (baseline and instrumentation) to 24/5 (Silero), 26/5 (activity), 30/5 (Sarvam), 31/5 (keyterms), 33/5 (normalization), 34/5 (benchmark), and **36/5** (final integration and timeout coverage). Dependency checks passed on native ARM64 Python 3.12.12.

## Phase 3.1 accuracy investigation

The fixture and scoring audit, direct provider controls, matched provider comparisons, preprocessing, chunking and keyterm experiments are in the [ASR investigation](asr_investigation.md). Original Phase 3 data remains immutable. Phase 3.1 operates on synthetic fixtures unless explicitly labeled otherwise. The separate consent recorder is ready for human validation.

## Phase 3.2 independent ASR validation

### Frozen corpus and audio validation

The 100-recording v1 manifest was committed as `c3780cd` before transcription. The acquisition code used seed `320042` to shuffle dataset row pages and their rows, skipping duplicate transcripts and repeated speaker IDs where supplied. It downloaded individual audio assets through the dataset viewer. One English clip was rejected before freeze. The prior fixture prompts and scores were preserved. [Manifest](../evaluation/results/phase32/manifest-v1.json)

| Source | Count | Content | License |
| --- | ---: | --- | --- |
| [FLEURS en-US test mirror](https://huggingface.co/datasets/Trelis/fleurs-en-test) | 20 | Human read US English | CC BY 4.0 |
| [FLEURS hi-IN Vistaar mirror](https://huggingface.co/datasets/Trelis/vistaar-hi-fleurs-test) | 20 | Human read Hindi | CC BY 4.0 |
| [MUCS mirror](https://huggingface.co/datasets/dianavdavidson/MUCS-Hinglish) | 20 | Human Hindi–English technical lecture segments, 20 distinct source speaker IDs | CC BY-SA 4.0 |
| [Bulbul v4 Flash](https://docs.sarvam.ai/api/api-guides-tutorials/models/bulbul) | 40 | 20 travel entities, 10 numeric and 10 complex requests, in English, Hindi and Hinglish across three voice personas | Sarvam account terms |

FLEURS is credited to Conneau et al. and uses read prompts. The English mirror was accessible while the direct FLEURS Indian English rows endpoint returned unavailable. The selected FLEURS mirrors expose no speaker identifiers. MUCS is credited to Diwan et al. Its lecture data comes from Spoken Tutorials and is licensed separately from the multilingual read portion of the event. Each chosen MUCS reference contains at least three Latin words and three Devanagari spans. Transcript review found mid-sentence switches in technical vocabulary and some segment fragments. These are source transcriptions. There was no manual re-transcription against every waveform. Common Voice and Kathbath were considered, and accessible FLEURS and MUCS subsets filled the human target. [Original MUCS dataset and license](https://navana-tech.github.io/MUCS2021/data.html)

The travel prompts and labels were fixed before transcription. Bulbul was a different TTS engine from the original eSpeak NG fixtures and shares a vendor with Saaras. The holdout is independent of our tuning. Provider training overlap is unknown, and read or technical speech and a shared-vendor TTS model limit generalization to live travel calls. [Synthetic prompts](../evaluation/results/phase32/prompts.json)

All 100 originals matched their checksums and decoded with FFmpeg. The human sources were 16 kHz mono and the TTS sources 24 kHz mono. Python SoXR produced 16 kHz mono signed PCM. The duration checks found no decode or conversion length mismatch, and the highest native full-scale fraction was 0.0081%. Twelve human clips had an energetic first or last 10 ms window and warrant caution about source boundaries. A boundary flag can come from speech or ambient noise. Full manual waveform and reference review would be needed to establish whether those clips cut a word. Source bytes stayed in the ignored audio cache. [Audio checks](../evaluation/results/phase32/audio-validation.json)

### Scoring and timing

Clean and noisy provider inputs use 320 ms leading silence, 1.2 s trailing silence and a real-time 100 ms packet schedule. Clean Sarvam and AssemblyAI start sending after the provider handshake, making first partial latency relative to the first input chunk and excluding the handshake. Finalization is observed provider speech-end to final transcript. Missing timestamps stay absent. The Chrome integration measures startup separately.

Raw, normalized and ICU script-aligned scores use the Phase 3.1 alignment and normalization for both references and hypotheses. WER and CER are corpus edit totals divided by corpus reference lengths and include failed recordings as empty hypotheses when there is no final. Per-recording raw hypotheses, aligned edit operations, per-utterance rates, entity outcomes and timing live in the result files. Entity scoring uses the fixed project station and airport aliases. Numeric scoring compares ordered values against predeclared labels with the existing bounded number parser. It may miss a valid rendering and does not score calendar or clock semantics beyond the written values. Entity and numeric scores are only calculated for labeled examples. The test does not translate, correct, or adapt transcripts.

The noisy subset uses two human recordings per language and four synthetic travel examples selected with the frozen seed. It adds the Phase 3.1 deterministic fan-like mixture at target SNR over the unpadded waveform, uses common headroom scaling if needed, then measures SNR after quantizing. Derived provider-input WAVs are kept in the ignored `metrics/phase32/noise/` cache, outside the original manifest. This is a controlled digital mixture and bypasses browser audio processing. It does not establish physical noise-suppression or echo cancellation performance.

Bill estimates use provider-reported usage and published list rates. Unreported failure usage is unknown. The 3,072-character synthetic generation is approximately ₹6.14 at the list rate before GST. [Sarvam pricing](https://docs.sarvam.ai/api/getting-started/pricing) · [AssemblyAI model coverage and pricing](https://www.assemblyai.com/products/streaming-speech-to-text)

### Sarvam clean results

The original and independent datasets use different prompts, sources and speech styles. WER and CER are shown as percentages within each cohort.

| Cohort | Recordings | Raw WER / CER | Normalized WER / CER | Script-aligned WER / CER |
| --- | ---: | ---: | ---: | ---: |
| Original eSpeak NG travel | 48 | 43.63 / 35.61 | 38.21 / 33.49 | 38.32 / 19.98 |
| Human FLEURS English | 20 | 24.06 / 7.06 | 5.59 / 2.37 | 5.59 / 2.37 |
| Human FLEURS Hindi | 20 | 27.21 / 24.42 | 20.30 / 22.48 | 20.61 / 12.79 |
| Human MUCS Hinglish | 20 | 66.93 / 41.97 | 48.02 / 35.63 | 46.62 / 33.59 |
| Synthetic travel English | 15 | 13.17 / 10.12 | 10.73 / 9.79 | 10.73 / 9.79 |
| Synthetic travel Hindi | 13 | 16.96 / 14.72 | 15.20 / 14.48 | 13.61 / 8.67 |
| Synthetic travel Hinglish | 12 | 11.25 / 14.36 | 10.62 / 14.52 | 10.84 / 5.11 |
| Independent synthetic travel total | 40 | 13.81 / 12.77 | 12.13 / 12.62 | 11.74 / 7.98 |

All 100 returned a final with zero provider error events. The reported 933.94 billed seconds correspond to about ₹7.63. Median first partial and provider speech-end to final were 2,156 ms and 244 ms for human recordings, and 1,333 ms and 226 ms for synthetic travel. Timing includes the sample padding and excludes preconnection. It reflects up to three concurrent streams per Sarvam job, with some overlap between the clean and noise jobs. [Clean corpus and per-utterance errors, S/D/I, timing and usage](../evaluation/results/phase32/clean.json)

The fixed entity detector found 23 of 30 labeled mentions and zero false positives on labeled examples. Precision was 100%, recall 76.67% and F1 86.79%. Human review of the seven misses found six mixed-script or orthographic variants of the expected name and one misspelled airport name. Examples include `अहमदाबाद Junction` for Ahmedabad Junction and `अंतर्राष्ट्रीय` where the Hindi alias uses `अंतरराष्ट्रीय`. The automated number parser credited 25 of 31 values. Manual comparison of all 31 labeled values to the final text credited 31 of 31. The six differences are hour formatting, ordinal dates, and the Hindi words for 1,750. This small read-speech sample provides limited evidence about spontaneous corrections or ambiguous numbers. [Numeric review](../evaluation/results/phase32/numeric-review.json)

### Matched fan-noise robustness

Each row uses the same source recordings at all three levels. The measured mixtures were within 0.002 dB of their targets. All 20 noisy streams returned finals. Provider-reported usage for the 20 new streams was 201.84 seconds, approximately ₹1.65, with clean results reused.

| Cohort | Metric | Clean | 10 dB | 5 dB |
| --- | --- | ---: | ---: | ---: |
| Human, six clips | Normalized WER / CER | 12.23% / 8.29% | 12.95% / 8.80% | 16.55% / 12.01% |
| Synthetic travel, four clips | Normalized WER / CER | 9.86% / 5.93% | 5.63% / 3.86% | 5.63% / 3.86% |
| Synthetic travel, four labeled names | Entity precision / recall / F1 | 100% / 100% / 100% | 100% / 100% / 100% | 100% / 100% / 100% |
| Synthetic travel, five labeled values | Parser / reviewed numeric accuracy | 4/5 / 5/5 | 4/5 / 5/5 | 4/5 / 5/5 |

The lower synthetic error reflects fewer edits in a four-clip sample and does not establish that added noise improves recognition. [Matched clean and noisy utterances](../evaluation/results/phase32/noise.json) · [Numeric review](../evaluation/results/phase32/numeric-review.json)

### Matched AssemblyAI check

Five examples per human language and five synthetic travel examples were selected from the frozen manifest with the same seed. The existing AssemblyAI 3.7 Realtime Agent adapter supported both languages and code switching. It received the same input PCM as Sarvam, verified by matching hashes, with sequential sessions and the existing single bounded retry policy.

| Matched cohort | Recordings | Sarvam normalized WER / CER | AssemblyAI normalized WER / CER |
| --- | ---: | ---: | ---: |
| Human English | 5 | 7.87% / 1.97% | 44.09% / 37.70% |
| Human Hindi | 5 | 18.56% / 19.22% | 18.56% / 11.19% |
| Human Hinglish | 5 | 31.94% / 27.46% | 41.67% / 47.16% |
| Synthetic travel | 5 | 0.00% / 0.00% | 27.78% / 32.80% |

Both providers returned finals on all 20 with zero provider errors in this check. Two English AssemblyAI hypotheses largely transcribed English into Devanagari, increasing word edit counts even when the intended English words were recognizable. On the five labeled synthetic examples, strict name recall was 5/5 for Sarvam and 1/5 for AssemblyAI. Both matched the two labeled numeric values. The zero-error Sarvam synthetic subset is smaller and easier than the full 40-fixture set.

Median first partial on the 15 human clips was 2,129 ms for Sarvam and 1,399 ms for AssemblyAI. On the five synthetic clips it was 2,170 ms and 707 ms respectively. These jobs ran with different concurrency. The adapter exposed no AssemblyAI speech-end timestamps for a comparable provider speech-end to final measurement. AssemblyAI reported 223 session seconds, approximately $0.028. The result shows clean finalization on these paced input streams. It does not erase the prior browser finalization failures. [Matched per-utterance results](../evaluation/results/phase32/assemblyai.json)

### Regression and configuration decision

All 43 Python tests and five JavaScript tests passed. The three near-start LiveKit Cloud trials used 27.59 Sarvam-billed audio seconds, about ₹0.23. Both paced trials recovered the same opening words. Full readiness evidence and its limitations are in the investigation. [Browser readiness](asr_investigation.md#browser-and-provider-readiness)

Keep **Sarvam Saaras v4 realtime, auto language, codemix finals, fast partials, 100 ms packets, SoXR to 16 kHz mono, backend RNNoise off and keyterms off**. AssemblyAI remains experimental given the higher matched error and previously observed browser instability. Deepgram remains deferred.

## Phase 4 conversational turn-taking

### Matched endpointing comparison

The 52-case evaluation comprises 28 deterministic text and VAD event traces, 12 human Hindi recordings from the cached LiveKit EoT validation set (CC BY 4.0), and 12 digital interruption controls. The human cases were selected with seed `40028` from 2–20 s recordings with at least one eligible mid-turn pause. A pause of 200 ms or more before the last labeled silence was scored as HOLD. The last silence start is the labeled speech end. Replay used actual Silero windows and supplied reference segments at a common simulated ASR delay of 160 ms after each labeled pause. This transcription timing is a controlled input and can differ substantially from live Sarvam. The timing of Smart Turn's synchronous replay excludes its compute time from the sample-clock delay. The live check includes asynchronous model and provider timing. [LiveKit EoT source and license](https://huggingface.co/datasets/livekit/eot-bench-data) · [Machine-readable comparisons and cases](../evaluation/results/phase4-turns.json)

| Cohort | Policy | False HOLD cutoffs | EOT precision / recall / F1 | Median delay |
| --- | --- | ---: | ---: | ---: |
| Synthetic events | Fixed 200 ms | 18/18 | 57.1 / 100 / 72.7% | 224 ms |
| Synthetic events | Fixed 400 ms | 15/18 | 61.5 / 100 / 76.2% | 416 ms |
| Synthetic events | Fixed 600 ms | 10/18 | 70.6 / 100 / 82.8% | 608 ms |
| Synthetic events | Fixed 800 ms | 7/18 | 77.4 / 100 / 87.3% | 800 ms |
| Synthetic events | Adaptive | 9/18 | 72.7 / 100 / 84.2% | 288 ms |
| Human Hindi | Fixed 200 ms | 17/23 | 36.7 / 91.7 / 52.4% | 204 ms |
| Human Hindi | Fixed 400 ms | 4/23 | 64.7 / 91.7 / 75.9% | 396 ms |
| Human Hindi | Fixed 600 ms | 1/23 | 91.7 / 91.7 / 91.7% | 592 ms |
| Human Hindi | Fixed 800 ms | 1/23 | 91.7 / 91.7 / 91.7% | 784 ms |
| Human Hindi | Adaptive | 11/23 | 47.8 / 91.7 / 62.9% | 272 ms |
| Human Hindi | Smart Turn v3.2 | 5/23 | 61.1 / 91.7 / 73.3% | 240 ms |

No expected EOT was missed on the 24 complete synthetic traces. Every policy missed one of 12 human EOTs. Additional commits count against EOT precision, even if they fall outside a labeled HOLD span. The synthetic traces intentionally stress pauses and have no waveform for Smart Turn. The Hindi comparison is small and has no independently labeled English or Hinglish human cohort.

Select **fixed 600 ms** for the prototype. It tied 800 ms on human false cutoffs at 4.35% and was 192 ms faster at the median. Its false cutoff rate was 55.6% on deliberately difficult synthetic traces, above the 5% target. Adaptive and Smart Turn had lower human replay medians with more premature commits. None of these replay results predicts live travel conversation accuracy.

### Optional detector and runtime

Smart Turn v3.2 runs on the ARM64 host using the pinned CPU ONNX model and the Whisper log-mel feature extractor. On 60 matched replay requests, feature extraction plus inference P50/P95/P99 was **44.0 / 59.1 / 191.6 ms**. Silero P50/P95/P99 was **0.099 / 0.117 / 0.187 ms** across 6,373 windows. The full offline harness used 4.54 process CPU seconds over 5.35 wall seconds with approximately 269 MiB peak RSS, including Parquet decoding and model imports. The upstream Smart Turn benchmark includes English and Hindi. Its published per-language results do not establish Hinglish performance here. [Smart Turn v3.2 model and benchmarks](https://huggingface.co/pipecat-ai/smart-turn-v3)

LiveKit's official detector supports English and Hindi. The full multimodal model uses LiveKit Inference. The local v1-mini documents roughly 310–340 MB per loaded model on the agent path, including per-process loading on macOS. The text multilingual model is roughly 396 MB on disk. The local checkout had neither compatible TurnSense artifacts nor LiveKit detector assets. Native compatibility for the LiveKit model was not verified in this repository. It was deferred within the optional model budget, and the app exposes no LiveKit semantic mode. [LiveKit detector requirements and language coverage](https://docs.livekit.io/agents/logic/turns/turn-detector/)

### Barge-in and Cloud integration

The 12 digital controls used one public LibriSpeech clip at different amplitudes as foreground or competing speech, plus a 440 Hz return-tone proxy and deterministic fan-like noise. All four foreground cases interrupted. All three competing-speech cases also interrupted, giving a false interruption rate of **3/8** and a missed interruption rate of **0/4**. The five tone and fan cases did not interrupt. The 160 ms confirmation matched the configured five Silero windows. These are repeated digital controls, not independent speakers or acoustic echo trials.

The selected-policy Cloud smoke used headless Chrome, synthetic eSpeak NG speech, LiveKit Cloud and the frozen Sarvam adapter. The first utterance contained a 450 ms inserted pause. The first commit occurred after the resumed clause. The interruption clip started during simulated return playback and yielded a separate second commit. ASR revisions yielded exactly two turn commits in total. The browser displayed both turns and cleared them on reconnect. Fixed-policy endpoint delays were **1,504 and 1,568 ms** after detected speech end. Smart Turn repeated the same scenario with **1,536 and 1,600 ms** delays. Both exceeded the 400 ms target. Waiting for provider transcript evidence accounted for much of the delay.

Cloud interruption confirmation took **160 ms**. The fixed-policy server took **0.070 ms** from the confirmed callback to cancelling the task and clearing its queue, for about **160.07 ms** of sample-clock confirmation plus server action. Audible cutoff at the browser was not timed. Fixed-policy Silero P50/P95/P99 was **0.49 / 1.07 / 2.11 ms**. VAD queue high-water was one window input per track and ASR high-water was two and eight packets. Both sessions accounted for all locally received ASR samples on delivery to the provider connection. The fixed-policy Python process used 11.5% median CPU relative to one core and 96.8 MiB peak RSS. The Smart Turn run used 18.2% and 142.1 MiB. The runs were short and do not establish sustained queue or memory bounds under load.

Preliminary runs sometimes returned a substituted destination or an incomplete provider transcript when the turn deadline expired. Other attempts reached browser connection without backend audio on reconnect and timed out. The final fixed and Smart Turn verification each reconnected on its first attempt. The app surfaces startup failure and the browser smoke bounds reconnect retries. No claim is made about physical echo rejection or a lossless transport path. [Fixed-policy Cloud results](../evaluation/results/phase4-cloud.json) · [Smart Turn Cloud results](../evaluation/results/phase4-smart-cloud.json)

### Regression and integration

All 53 Python and five JavaScript tests passed. New tests cover early transcripts, hold and commit transitions, duplicate finals with different provider IDs, repair candidates versus ASR revisions, timeouts, generation races, stale acoustic predictions and cancellation ownership. The original ASR configuration and startup buffer remain in use. [Reproduction commands](../README.md#phase-4-conversational-turns) · [Phase 5 turn and cancellation contract](../ARCHITECTURE.md#phase-5-turn-and-cancellation-contract)

## Phase 5 travel intelligence

### Registry and resolution

The local directory has **36 entities** across 10 Indian cities. It contains 16 stations, 10 airports and 10 city records, with 163 normalized names, codes and aliases. Canonical railway codes come from Indian Railways and airport identifiers from the carrier's IATA-code list. The civil aviation ministry report provides official airport naming context. Historical names and Hindi, Romanized and mixed-script aliases are editorial, including explicitly reviewed ASR variants. The source pages are references for individual facts. No external database dump, artwork or article text is redistributed, and no open-data license is asserted for the source pages. [Indian Railways station directory](https://indianrailways.gov.in/station_name.pdf) · [Air India Express airport codes](https://www.airindiaexpress.com/en-in/book-flights/domestic-flights) · [Civil Aviation Ministry annual report](https://www.civilaviation.gov.in/sites/default/files/2025-03/Annual%20Report%20Civil%20Aviation%20for%20the%20year%202024-25%20English_0.pdf)

Resolution checks canonical identifiers and normalized aliases, then retrieves lexical candidates with RapidFuzz and compares eSpeak NG IPA pronunciations with weighted phonetic edits. Context considers the expected entity kind, known city and the other endpoint. An unresolved city-level rail request asks which station. Airports can resolve through an unambiguous city mapping in the registry, with a clarification for Mumbai. Scores are ranking scores with no probability calibration. eSpeak NG ran natively on Apple Silicon through its CLI and is GPL-3.0-or-later. Epitran and PanPhon were reviewed for transliteration and phonological feature comparison. They were deferred because the existing eSpeak installation already provided IPA without another dependency chain. [eSpeak NG](https://github.com/espeak-ng/espeak-ng) · [Epitran](https://github.com/dmort27/epitran) · [PanPhon](https://github.com/dmort27/panphon) · [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)

The 60 entity cases contain 52 valid mentions and eight expected abstentions. Top-1 counts abstention as a miss on a valid mention. Recall@5 and reciprocal rank use the ranked candidates before abstention. Coverage is the fraction of all cases given a canonical selection.

| Resolver | Top-1 | Recall@5 | MRR | Coverage | P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Exact aliases and identifiers | 69.2% | 69.2% | 0.692 | 60.0% | 0.007 ms |
| Lexical fuzzy | 88.5% | 100% | 0.978 | 76.7% | 0.031 ms |
| Lexical and phonetic | 88.5% | 100% | 0.978 | 76.7% | 109.6 ms |
| Context reranking | 92.3% | 100% | 0.981 | 80.0% | 3.35 ms |

The final stage selected 48 of 52 valid mentions and abstained on four valid and all eight negative inputs. None of the 48 selections were wrong in this set. Phonetics added no aggregate lift here. The phonetic pass includes cold eSpeak subprocesses, and the subsequent context pass reuses cached IPA. The contexts and examples cover a small part of the Indian travel domain. [Per-case decisions and timing](../evaluation/results/phase5-travel.json)

### Frozen text evaluation and supervised replay

The 180 authored cases were frozen in `b172597` before scoring with a December 10, 2026 reference in Asia/Kolkata. There are 60 entity, 40 intent and slot, 30 numeric and date, 30 dialogue, and 20 tool cases. Known Phase 3 examples were scored separately. The first pass identified concrete mistakes in intent priority, route extraction and bare replies to clarifications. These were fixed and replayed on the same frozen labels. The replay measures those known regressions and does not provide an independently unseen post-fix score. [Frozen cases](../evaluation/travel/holdout-v1.json) · [First-pass summary](../evaluation/results/phase5-initial-summary.json)

| Metric | First pass | Final replay |
| --- | ---: | ---: |
| Intent accuracy / macro-F1 | 95.0% / 94.6% | 100% / 100% |
| Micro slot precision / recall / F1 | 96.2% / 96.2% / 96.2% | 100% / 100% / 100% |
| Numeric and date exact match | 30/30 | 30/30 |
| Dialogue joint goal | 28/30 | 30/30 |
| Correction accuracy | 17/20 | 20/20 |
| Tool selection, including no dispatch | 27/30 | 30/30 |
| Expected tool arguments | 18/21 | 21/21 |
| Tool validation and failure handling | 20/20 | 20/20 |

The six unsupported/unknown intent cases were identified on both passes. The final intent set had 52 annotated slot fields. The numeric suite includes 12 budgets, nine outbound dates, one return date, four counts and four time preferences. The final dialogue replay preserved all 59 designated slots and asked the expected clarification in 9/9 cases. None of those nine cases dispatched a tool. Tests separately verify cancellation propagation, session isolation, generation checks, quote expiry, response validation and bounded retries. A result arriving after its generation is retired is discarded.

For the six previously reviewed Phase 3.2 hypotheses, downstream parsing recovered the ordinal dates, clock times and 1,750-rupee expression that the old scorer missed. The unqualified “8:00 बजे” retained the recognized hour and requested AM/PM. Those ASR transcripts did not need numeric correction. The development section also records eleven inspected entity examples, including three Phase 3.1 browser hypotheses.

Across dialogue turns, median extraction, entity resolution, dialogue state update and tool time were about **0.14 / 0.009 / 0.10 / 0.06 ms**. Corresponding P95 values were **0.21 / 0.013 / 0.17 / 0.083 ms**. The separate mock validation suite ran non-injected executed requests at **0.37 ms median**, including dispatcher validation. These timings measure local processing, with many exact aliases, and exclude ASR, endpointing and browser polling. Tool suite latencies exclude deliberately injected timeout, rate-limit and malformed-response cases.

### Voice integration and limits

A completed headless Chrome and LiveKit Cloud smoke committed “Find flights from Pune Airport to Delhi Airport tomorrow” to a simulated `iata:PNQ` → `iata:DEL` search. The next committed turn corrected the party size from one to three while preserving both canonical endpoints and the resolved travel date. Each returned six mock offers. The two tool calls took about 0.65 ms and 0.52 ms locally. An additional replay transcribed Pune as Bikaner. The resolver asked for the origin and skipped dispatch. Earlier origin-correction clips also produced incomplete or incorrect ASR text. These are limited synthetic smoke observations, with no measured end-to-end voice accuracy or evidence of production inventory. [Passing Cloud trace](../evaluation/results/phase5-cloud.json) · [Cloud abstention trace](../evaluation/results/phase5-cloud-clarification.json)

The grammar covers common English, Hindi and Hinglish travel forms, with bounded rule coverage for free-form phrasing. The directory, numeric grammar and clarification wording are India-focused. Provider substitutions that exactly match another valid identifier can require user confirmation and are outside the measured safety of the negative examples. Real schedules, route eligibility, fares, PNR data and cancellation terms are outside the mock. The evaluation does not reopen ASR or endpointing optimization. [Phase 6 result contract](../ARCHITECTURE.md#phase-6-structured-result-contract)

The complete regression suite passed with **73 Python tests and five JavaScript tests**. The 20 new Python tests cover registry integrity and alias collisions, typed parsing, slot preservation and reset, ambiguity and partial-transcript guards, callback and session isolation, deterministic paired-offer budgets, and generation-scoped cancellation. [Reproduction commands](../README.md#phase-5-simulated-travel-intelligence)

## Phase 6 grounded streaming voice agent

### Provider and grounding checks

The optional hosted planner is OpenRouter `google/gemini-2.5-flash-lite` using the documented streaming Chat Completions API and a strict Pydantic topic schema. Travel offers, PNR and running status, refunds, cancellation policy, missing information, errors, and clarifications use deterministic text. The planner can select only a short prewritten general travel reply. It receives no tool schema, travel offers or prices. An invalid plan, timeout or provider failure falls back to fixed text. [OpenRouter model and pricing](https://openrouter.ai/google/gemini-2.5-flash-lite)

Sarvam `bulbul:v4-flash` produces incremental 24 kHz mono PCM16 through its WebSocket. The verified personas are `simran_en_customer` for English, `amit_hi_conversational` for Hindi and `ishita_enhi_customer` for Hinglish. The initial standalone live probe received three chunks for each language and measured 458, 155 and 134 ms to first audio, respectively. A connection is reusable within a room and is retired when its active flush is cancelled. The optional local eSpeak batch fallback can synthesize and resample before any hosted audio has been emitted. It cannot supply microphone transcription. [Sarvam voice catalog](https://docs.sarvam.ai/api/api-guides-tutorials/models/bulbul) · [Streaming protocol](https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/streaming-api/web-socket) · [Provider probe results](../evaluation/results/phase6-provider-probes.json)

The 42-case text suite was frozen at `a3aebb6`. All 42 passed. Display facts matched on 16/16 labeled responses, and numeric speech strings matched on 17/17, including individual PNR digits. All seven inconsistent or unsupported tool results were rejected, all three injected planner failures returned deterministic fallbacks, and both cancellation and stale-work cases passed. Zero cases emitted the unsupported claims tested. The scoring predicate for the simulated label was made case-insensitive to count sentence-initial “Simulated.” The fixture labels stayed frozen. This is text evidence for rendering values such as INR 4,250, dates, times and passenger counts. It does not independently score spoken pronunciation or number recognition. [Frozen fixture](../evaluation/voice/holdout-v1.json) · [Grounding results](../evaluation/results/phase6-grounding.json)

### Full voice path and cancellation

Chrome decoded non-silent synthesized audio in six successful synthetic Cloud checks. The five required scenarios were an English flight search, a Hinglish flight search, a missing-origin clarification, a correction preserving route and date, and interruption during streamed speech. A sixth run used the hosted planner for a baggage question. The Hinglish fixture was synthesized using Bulbul, and the others used eSpeak NG. An earlier pure-Hindi run received incomplete ASR text and played a clarification. The browser runs used synthetic microphone injection with capture enhancements disabled for the test. Production capture settings remain configurable. [Scenario events, browser measurements, and failed rechecks](../evaluation/results/phase6-cloud.json)

During barge-in, generation 1 was interrupted by a passenger correction. Its first candidate speech sample was preserved, confirmation took **160 ms**, and the server cleared the queue in **0.085 ms**. The last submitted frame was **1.34 ms before confirmation**. The old generation retired with the same 95 submitted frames recorded at cancellation, and generation 2 returned the corrected result. The browser last observed non-silent PCM from the old stream about 790 ms after injection of the second fixture, which includes the fixture's leading silence and receiver buffering. This browser measurement is not an audible speaker cutoff. Physical echo rejection remains unverified.

An initial LiveKit publish attempt used an unspecified source and was rejected by the existing microphone-source token limit. The successful runs used the required source without broadening grants. After the passing runs, Sarvam returned **402** on both ASR and TTS rechecks. No additional hosted result was obtained after that point. The local batch TTS fallback was verified with real eSpeak PCM behind an injected 402, and the cancellation test verified that partial hosted output is never replayed with fallback. Fresh full live runs require resolving the Sarvam account condition.

### Latency and cost

The following measurements use the successful synthetic Cloud runs. Medians and ranges are used for the small per-turn samples. The two chunk metrics have enough observations for upper percentiles. The browser estimate uses the fixture waveform's last energetic sample and the first non-silent Chrome analyser reading on the same browser clock.

| Stage | N | P50 | Range |
| --- | ---: | ---: | ---: |
| Detected speech end to turn decision, sample clock | 8 | 1,520 ms | 1,216–1,664 ms |
| Last ASR final before the corresponding turn decision | 8 | 0.35 ms | 0.11–0.48 ms |
| Intent and slot extraction | 8 | 3.89 ms | 0.60–8.68 ms |
| Entity resolution when performed | 5 | 0.10 ms | 0.05–0.11 ms |
| Dialogue processing outside entity resolution | 8 | 0.94 ms | 0.38–3.30 ms |
| Mock tool validation and execution when performed | 6 | 0.61 ms | 0.30–2.19 ms |
| Bulbul request to first audio | 8 | 337 ms | 111–419 ms |
| Structured result to first locally accepted LiveKit frame | 8 | 410 ms | 204–1,853 ms |
| Fixture speech end to browser non-silent PCM | 8 | 2,445 ms | 2,337–4,073 ms |

The hosted baggage plan took 1,443 ms to its first token and 1,466 ms to completion. Seven synthesized streams reached their completion event. The median audio duration was 19.90 s and observed stream-to-completion real-time factor was 1.018. These include the playback bridge's backpressure, so they describe consumption in the integrated pipeline. Across 80 chunks, sizes were 3,840–122,880 bytes. Across 72 inter-chunk intervals, P50/P95/P99 were 995/2,561/2,564 ms, also including playback pacing. Browser PCM RMS peaks were 0.235–0.310 full scale. Stages can overlap and should not be summed. Successful traces carry room-local relative timings. The current instrumented path also records extraction, entity, tool and dialogue stamps on a common server monotonic clock, with the delivered activity time remaining on the sample clock. The post-instrumentation Cloud recheck could not populate those newer fields because the recognizer returned 402. [Machine-readable latency summary](../evaluation/results/phase6-cloud-summary.json)

The six successful Cloud cases reported 152.25 billed ASR seconds, approximately **₹1.24** at ₹0.49/min. The 1,941 submitted TTS characters before inter-fragment spaces estimate **₹3.88** at ₹2/1,000 characters. This is an estimate, including text submitted for the interrupted generation. The single hosted Cloud planner request reported **$0.0000087** for 51 tokens. These amounts exclude failed/preliminary runs, test fixture generation, additional probes, any account discounts and tax. [Sarvam list pricing](https://docs.sarvam.ai/api/getting-started/pricing) · [Exact verification commands](../README.md#phase-6-complete-voice-agent)

The final regression runs passed **85 Python tests and five JavaScript tests**. The new tests cover frozen fact checks, locale and identifier rendering, planner schema rejection, persistent streaming and retirement on abort, stale-frame prevention, and the local fallback. The earlier ASR and turn-taking regressions ran alongside these tests.

## Phase 7 latency and reliability

Sarvam ASR and hosted TTS worked again on the fresh recheck. The archived Phase 6 reference remains 2.45 seconds at the median from synthetic speech end to decoded browser audio. The Phase 7 runs observed late or incomplete transcripts and variable synthesis timing. Report actual Cloud passes alongside the matched local search timings and modeled endpointing results. [Phase 7 report, comparisons and reproduction commands](latency_optimization.md)

## Phase 8 final evaluation

The tracked inventory reached 500 heterogeneous component and integration cases. Phase 8 froze 68 text cases and 10 new synthetic Cloud scenarios. The first pass yielded 21/30 travel requests, 13/20 conversations, 16/18 challenge cases and 2/10 end-to-end voice tasks. All 12 Cloud turns produced decoded audio, while late or incomplete recognition and ambiguous entity resolutions limited task success. The successful-response browser latency median was 2.71 seconds over two turns. [Final evaluation, failure classifications and demo](final_evaluation.md)
