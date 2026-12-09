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
