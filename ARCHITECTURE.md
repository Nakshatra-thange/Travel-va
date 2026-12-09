# Transport architecture

The browser serves as the microphone publisher and remote audio subscriber. LiveKit Cloud handles signaling, ICE traversal, WebRTC media forwarding, and Opus negotiation. The Python participant subscribes to microphone audio and can publish a short smoke-test tone when enabled.

1. The aiohttp server serves the page and a locally installed LiveKit JavaScript SDK from loopback. The browser requests ordinary mono microphone capture with browser AEC, noise suppression, and AGC enabled.
2. A same-origin POST to `/token` creates a private, randomly named room by connecting its Python receiver. The endpoint returns a five-minute room-scoped JWT with a random participant identity. The JWT allows publishing a microphone track and subscribing to audio. The signing secret stays in Python. The default receiver grant is subscribe-only.
3. LiveKit RTC delivers an asynchronous stream of decoded PCM to `consume`. Future stages can implement its optional async frame callback. Keep callback work bounded or hand frames off to a bounded worker queue.
4. LiveKit manages transient network recovery. Each session has a join deadline and a short grace period for participant reappearance. Receiver disconnect ends the session. Server shutdown cancels session tasks, closes audio streams and rooms, and flushes queued metrics.
5. The browser records capture settings and selected outbound WebRTC statistics. The backend records receiver stats and per-frame metadata. A bounded queue batches JSONL writes on a worker thread.

The RTC and API SDKs cover media transport and token signing directly. Agent dispatch and agent sessions can be introduced if later phases need them. aiohttp keeps HTTP and receiver lifecycle in one asynchronous process. Native HTML and JavaScript keep the browser setup small.

## Local token endpoint

The service binds to `127.0.0.1:8080`, validates the Host header and POST Origin, limits concurrent sessions, and prevents caching token responses. Every browser connection gets a fresh room. If deploying beyond loopback, add user authentication, TLS, and rate limits before exposing token issuance.

## Audio format

Browser capture and codec clock rate are separate from decoded PCM. The browser requests mono and leaves format negotiation to LiveKit/WebRTC. LiveKit's Python AudioStream output contract requests 48 kHz, one channel, and leaves frame size at the SDK default. PCM is passed through from that SDK stream without application-level resampling, batching, or processing. The SDK or browser can internally convert source formats to honor these interfaces. The eight-frame receive queue bounds application-side latency if the consumer stalls.

Official references: [LiveKit Python AudioStream](https://docs.livekit.io/reference/python/livekit/rtc/audio_stream.html), [LiveKit JavaScript SDK](https://docs.livekit.io/reference/client-sdk-js/), [LiveKit token grants](https://docs.livekit.io/frontends/reference/tokens-grants/).
