# Phase 1 measurements

The server appends JSONL to `metrics/transport.jsonl`. Rows include a UTC timestamp and server monotonic timestamp with a room identifier when applicable. Browser events report durations measured with `performance.now()`. PCM stays in memory.

| Event | Measurement |
| --- | --- |
| `backend_connected`, `browser_connected` | Local duration of the respective SDK connect call. Endpoint provisioning, the microphone prompt, and publishing have separate timing. |
| `first_frame` | Local elapsed backend time from the start of the frame consumer to its first decoded frame. |
| `frame` | Backend frame observation time, actual PCM sample rate, channels, samples per channel, duration, and time since the previous observed frame. |
| `frame_rate` | Frames per second over successive local windows of roughly one second. |
| `browser_capture` | Settings reported by the browser for capture rate, channels, echo cancellation, noise suppression, and automatic gain control. Unsupported settings are omitted. |
| `browser_webrtc` | Outbound codec MIME type, RTP clock rate and channels, and transport or RTCP statistics when reported. RTT comes from the remote-inbound RTP report when present, otherwise from the selected ICE pair. |
| `backend_webrtc` | SDK codec, inbound RTP, remote-outbound RTP, and candidate-pair statistics where available. Fields and counters come from the SDK report. |
| Reconnect and disconnect events | Browser and backend SDK notifications. |
| `process` | CPU time over wall time as a percentage of one core, plus peak process RSS in bytes, sampled every five seconds. |

RTP codec channels can describe a codec capability. Use capture settings and PCM frame metadata to inspect actual channel layout at each interface. Jitter and RTT describe WebRTC transport and can be missing. Packet loss is a cumulative statistic. For interval loss, compare counters within one uninterrupted stream and reset the baseline when the stream or report changes.

Frame timing includes SDK delivery, local scheduling, and any consumer backlog. RTT measures a round trip to a WebRTC peer or ICE endpoint. Measuring one-way microphone-to-backend or acoustic round-trip latency would require a suitable reference signal and synchronized or correlated endpoints.

The receive queue can drop old buffered frames under load. WebRTC packet counters describe the network path, while `metrics_dropped` counts telemetry rows discarded when the writer queue fills. Files grow until rotated or removed locally.

Reference: [LiveKit WebRTC transport statistics](https://docs.livekit.io/robotics/media/performance/stats/).

## Phase 1 baseline verified on December 9, 2026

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
