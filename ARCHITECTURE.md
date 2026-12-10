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
