# Travel Voice Transport

Phase 1 connects a browser microphone to a Python receiver through LiveKit Cloud. The optional server-generated tone checks the reverse audio path.

## Setup on Apple Silicon

From this directory, use a native ARM64 Python 3.11 or 3.12 and Node.js 22 or newer. The supplied `.env` should contain the three variables shown in `.env.example`.

```sh
python3.12 -c 'import platform; assert platform.machine() == "arm64"; print(platform.machine())'
python3.12 -m venv .venv
.venv/bin/python -c 'import platform, sys; assert platform.machine() == "arm64" and sys.prefix != sys.base_prefix; print(platform.machine(), sys.version.split()[0])'
.venv/bin/python -m pip install -r requirements.txt
npm ci
```

## Run the tests

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/browser.test.js
```

The Python suite includes a loopback HTTP integration test. The JavaScript suite checks microphone error messages with simulated device errors.

## Verify microphone streaming and remote playback

In one terminal run:

```sh
.venv/bin/python -m transport.server --test-tone
```

In another terminal run:

```sh
open http://127.0.0.1:8080/
tail -F metrics/transport.jsonl
```

1. Click **Connect** and grant microphone access. Speak and confirm the level meter responds and the log contains `first_frame`, continuing `frame` records, and periodic `frame_rate` records.
2. Listen for the one-second tone played by the Python participant. If browser autoplay blocks it, click **Enable remote audio** as soon as it appears. Reconnect to repeat the tone. Use headphones if you want to avoid acoustic feedback into the microphone.
3. Leave the connection up for at least 10 seconds. Open **Audio diagnostics** to inspect the actual capture settings and codec. Look for `browser_webrtc` and `backend_webrtc` in the log. The first browser sample can precede the browser's receipt of RTCP feedback.
4. Click **Mute**, verify the indicator goes quiet, then **Unmute** and speak again. Click **Disconnect** and confirm that the browser stops using the microphone. Allow up to 12 seconds for the receiver to close after the participant leaves.
5. To verify permission denial, block microphone access in the browser's site settings and click **Connect**. Expect a clear error and an enabled Connect button. Restore the permission when done.
6. Stop the server with Ctrl+C. Startup without the test tone uses `.venv/bin/python -m transport.server`.

See [architecture](ARCHITECTURE.md) and [metric definitions](docs/evaluation.md).

## Compare browser echo cancellation on and off

Start the server with `.venv/bin/python -m transport.server --test-tone` and open `http://127.0.0.1:8080/`. If a server from before the change is already running, restart it to include the requested setting in server metrics. The page defaults to echo cancellation enabled. Use **Disconnect** before changing the checkbox, then **Connect** to apply it to a new microphone track.

Open **Audio diagnostics** and compare `echo_cancellation_requested` with `echo_cancellation`. A reported `null` means the browser did not provide a setting. Keep **Noise suppression** set to WebRTC and **Automatic gain control** checked for this comparison and verify that `noise_suppression` and `auto_gain_control` report on in both modes.

For a qualitative comparison, use speakers with the same volume, microphone position, room, and browser across trials.

1. **Echo-only:** Stay silent while the remote tone plays. Observe whether the microphone meter reacts to the tone with echo cancellation on and off.
2. **Double-talk:** Reconnect for each setting and speak the same phrase continuously as the tone plays. Observe whether the meter still responds to speech during playback.
3. Check for new `first_frame` and `frame` events for each connected room. The meter and logs verify microphone activity and frame delivery. Listening verifies that the tone played. These observations cannot quantify residual echo, speech distortion, or ERLE.


## Compare browser noise suppression on and off

From `voice-a`, stop any older server with Ctrl+C and run:

```sh
.venv/bin/python -m transport.server --test-tone
```

In a second terminal from the same directory:

```sh
open http://127.0.0.1:8080/
tail -F metrics/transport.jsonl
```

1. Leave **Echo cancellation** and **Automatic gain control** checked. Connect with **Noise suppression** set to WebRTC, then inspect `noise_suppression_requested` and `noise_suppression` in **Audio diagnostics**. The reported value can be `null` when unavailable. Confirm AEC and AGC both report on.
2. In turn, run a fan, tap the same keys at a steady pace, and play background speech from a separate device. For each source, use a short noise-only interval and then speak the same phrase over the noise. Keep the room, noise level, and microphone position fixed.
3. Disconnect, set **Noise suppression** to Off, and reconnect. Verify that the browser reports suppression off and still reports AEC and AGC on. Repeat the same noises and phrases. Check the microphone meter, backend frame logs, mute and unmute, and return tone in both modes.

This checks capture and transport. For a subjective audio comparison, monitor the transmitted microphone track on a separate receiver with headphones. The local meter combines speech and noise, and the return tone checks the reverse path. Neither yields an acoustic quality score.

## Optional native RNNoise on Apple Silicon

On Apple Silicon macOS 15 or later, install the pinned Xiph RNNoise 0.2 ARM64 library locally with `sh scripts/install-rnnoise-macos.sh`, then restart the server. The installer downloads a published MacPorts binary archive, verifies its SHA-256, and extracts the dylib and license into the ignored `.native/` directory. Select **RNNoise** before connecting. **WebRTC** remains the default and **Off** disables noise suppression. RNNoise requires the browser to report its own noise suppression off, preventing stacked suppression. The server returns an explicit error if RNNoise was selected and the native library could not be loaded.

RNNoise is distributed under the BSD 3-Clause license. [Xiph release](https://github.com/xiph/rnnoise/releases/tag/v0.2) · [MacPorts package](https://packages.macports.org/rnnoise/)

## Compare browser gain control

Leave AEC and your chosen suppression mode fixed, then reconnect with **Automatic gain control** on and off. Confirm the requested and reported AGC values in **Audio diagnostics**. For each run speak quietly, normally, and loudly at a consistent distance. Compare `audio_input_levels` JSONL summaries for RMS, peak, and percentage of full-scale samples. These summaries describe the signal arriving at Python after browser processing and WebRTC transport.

## Run the full preprocessing pipeline

```sh
.venv/bin/python -m pip install -r requirements.txt
npm ci
# Optional on Apple Silicon if you want the RNNoise mode
sh scripts/install-rnnoise-macos.sh
.venv/bin/python -m transport.server --test-tone
```

Open `http://127.0.0.1:8080/`. Choose microphone processing before connecting. Defaults are AEC on, WebRTC noise suppression, AGC on, and 16 kHz backend output. Uncheck **16 kHz backend output** to keep the 48 kHz PCM rate. In another terminal, use `tail -F metrics/transport.jsonl` to inspect transport and preprocessing events. Stop the server with Ctrl+C to drain active streams and metrics. See [the downstream PCM interface](ARCHITECTURE.md#backend-pcm-pipeline).

## Reproduce Phase 2 checks

From `voice-a` with the prerequisites above:

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/browser.test.js
.venv/bin/python -m evaluation.benchmark --write-fixtures metrics/fixtures --output metrics/offline.json
.venv/bin/python -m evaluation.browser_smoke --output metrics/browser.json
.venv/bin/python -m evaluation.cloud_smoke --output metrics/cloud.json
```

The browser smoke uses installed Google Chrome in an isolated headless profile with a synthetic microphone. It runs on an ephemeral local port. The two live smokes use the existing LiveKit Cloud credentials. Browser mode C is skipped when RNNoise is absent. Offline fixtures and browser capture results serve different purposes. See [the evaluation notes](docs/evaluation.md).

## Run speech perception

```sh
cd /Users/nakshatravijaythange/Downloads/travel/voice-a
.venv/bin/python -m pip install -r requirements.txt
npm ci
sh scripts/install-silero.sh
.venv/bin/python -m transport.server --asr-provider sarvam
```

Add `SARVAM_API_KEY` to `.env` before starting this mode. The browser publishes microphone audio through LiveKit Cloud and the Python receiver sends continuous 16 kHz PCM to Sarvam for transcription. Omitting `--asr-provider sarvam` keeps paid ASR off. Use `--vad` for local Silero detection only. Deepgram remains deferred while its key is unavailable.

Open `http://127.0.0.1:8080/`, leave **16 kHz backend output** checked, and select **Connect**. Try “Find a train to Hazrat Nizamuddin,” “अहमदाबाद जंक्शन के लिए दो टिकट चाहिए,” and “KSR Bengaluru वाली train का fare बताओ.” Pause for a couple of seconds after each to see the interim revision turn into a final transcript. Sarvam can output English words and Devanagari in the same final. To test return audio at the same time, add `--test-tone`. To run a separate biasing trial, restart with `--travel-keyterms`. The matched pilot found over-biasing, so hints default off.

Inspect timing and sample accounting in `metrics/transport.jsonl`. Raw live transcript text is retained only in the room's bounded browser feed. The feed provides a separate normalized field while the page displays raw provider text.

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/browser.test.js
.venv/bin/python -m evaluation.perception_benchmark --generate-only
.venv/bin/python -m evaluation.perception_benchmark --limit 9 --profiles clean noisy biased-noisy rnnoise-noisy
.venv/bin/python -m evaluation.perception_benchmark --limit 48 --profiles clean
.venv/bin/python -m evaluation.perception_integration --output metrics/perception-integration.json
```

The fixture generator requires eSpeak NG. The benchmark and integration commands make live Sarvam calls for uncached audio. The integration smoke also requires installed Chrome and injects a public speech fixture into an isolated browser MediaStream. [Evaluation provenance, scoring and results](docs/evaluation.md#phase-3-transcript-and-benchmark-measurement-policy)

## Phase 3.1 ASR verification

Use `--asr-provider sarvam` for the current default recognition configuration, or `--asr-provider assemblyai` to try the experimental AssemblyAI 3.7 Realtime Agent adapter. AssemblyAI accepts `ASSEMBLYAI_API_KEY` or the existing `ASSEMBLY_API_KEY` alias. Wait for **Listening** before speaking. This avoids making the opening words compete with provider startup. Keep Sarvam keyterms and backend RNNoise off for an initial comparison. Paid recognition remains opt-in. [Investigation](docs/asr_investigation.md)

Reproduce the local fixture audit and selected streaming comparisons from the project directory:

```sh
.venv/bin/python -m evaluation.perception_benchmark --generate-only
.venv/bin/python -m evaluation.asr_accuracy
.venv/bin/python -m evaluation.asr_experiments --conditions sarvam_rest sarvam_direct direct_same_pcm sarvam_pipeline --output metrics/direct.json
.venv/bin/python -m evaluation.asr_experiments --conditions sarvam_pipeline assembly_agent fan_10 assembly_agent_fan --concurrency 1 --output metrics/providers.json
.venv/bin/python -m evaluation.asr_experiments --conditions sarvam_pipeline chunk_20 chunk_40 chunk_80 short_tail --output metrics/streaming.json
.venv/bin/python -m evaluation.phase31_summary
```

The audit uses ICU's `uconv` when installed for a separate script-aligned score. The comparison command makes paid requests only for uncached successful configurations. Provider errors remain visible in each output.

### Record natural speech

Start the separate local recorder:

```sh
cd /Users/nakshatravijaythange/Downloads/travel/voice-a
mkdir -p metrics/natural-audio
.venv/bin/python -m http.server 8090 --bind 127.0.0.1 --directory evaluation/recording
```

Open `http://127.0.0.1:8090/`. Select a prompt, check the consent box, and click **Record**. Speak naturally with invented details, then stop and review the playback. Enter what you actually said, including any fillers and corrections. Download both the audio and its matching JSON, then move the pair to `metrics/natural-audio/` or another private folder. Discard the take before selecting the next prompt. The page never uploads the audio and has no automatic saving. Keep the held-out prompts out of development comparisons until the configuration is frozen.

## Phase 3.2 independent ASR validation

The prototype uses **Sarvam Saaras v4 realtime** with automatic language detection, codemix finals, fast partials, 100 ms packets and 16 kHz mono PCM via SoXR. Keep backend RNNoise and keyterms off for this configuration. AssemblyAI remains experimental and Deepgram is deferred.

Start the server with `.venv/bin/python -m transport.server --asr-provider sarvam`. Wait for **Listening** after connecting. The backend keeps a bounded FIFO of PCM it receives during the ASR handshake and sends buffered audio at its original cadence. The browser reports a startup timeout and lets you reconnect.

From the repository root, with FFmpeg, FFprobe and ICU `uconv` available:

```sh
# Optional recovery if public recordings are missing from the local cache.
.venv/bin/python -m evaluation.independent_asr restore-public
.venv/bin/python -m evaluation.independent_asr validate

# These commands use existing cached scores or make paid requests for uncached input.
.venv/bin/python -m evaluation.independent_asr clean
.venv/bin/python -m evaluation.independent_asr noise
.venv/bin/python -m evaluation.independent_asr assemblyai

# Reproduce the startup check with Chrome, LiveKit Cloud and Sarvam.
.venv/bin/python -m evaluation.perception_integration --fixture-id en-01 --seconds 1 \
  --asr-delay-ms 1200 --no-test-tone --output metrics/phase32/readiness-repeat.json

.venv/bin/python -m unittest discover -s tests -v
node --test
```

Add `--offline` to a scoring command to reuse cached provider responses without making API calls.

The [frozen manifest](evaluation/results/phase32/manifest-v1.json) records each source and checksum. Original audio lives in the ignored `metrics/phase32/audio/` cache. Preserve the 40 synthetic originals when moving the validation run to another machine. Generating audio again with a hosted model can produce different bytes. `build` is the paid acquisition command for an unfrozen workspace. It refuses to overwrite the v1 manifest. [Method and results](docs/evaluation.md#phase-32-independent-asr-validation)

## Phase 4 conversational turns

Run the selected fixed 600 ms policy with cancellable simulated playback:

```sh
.venv/bin/python -m transport.server --asr-provider sarvam \
  --endpointing fixed --fixed-silence-ms 600 --simulate-agent
```

Open [the local browser app](http://127.0.0.1:8080/), connect, and wait for **Listening**. Say “I want to book a flight to,” pause briefly, then say “Delhi tomorrow.” Check **Turn-taking diagnostics** for one committed turn. When the simulated return tone plays, say “Actually, three passengers, please.” Check the interrupted generation and the next committed turn. Disconnect and reconnect to verify that the previous committed turn and interruption clear. The tone is simulated playback. It does not invoke travel services or generate a response.

Use `--endpointing adaptive` for the lightweight heuristic, or choose `200`, `400`, `600` or `800` with `--fixed-silence-ms`. `--interrupt-ms` and `--interrupt-probability` default to 160 and 0.75. Conversational mode requires the frozen Sarvam configuration. Browser processing remains configurable with backend RNNoise off. Omit `--simulate-agent` to observe turn commits without playback.

Smart Turn v3.2 is optional. Install the feature extractor and fetch the pinned 8.7 MB CPU model. The server checks its SHA-256 and runs it through the existing native ONNX Runtime:

```sh
.venv/bin/python -m pip install 'transformers==4.57.6'
curl -fL --create-dirs \
  'https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx' \
  -o .native/smart-turn-v3.2-cpu.onnx
.venv/bin/python -m transport.server --asr-provider sarvam --endpointing smart-turn
```

Reproduce the checks from the repository root. The Cloud command uses headless Chrome, eSpeak NG, and the LiveKit and Sarvam credentials from `.env`. It makes live provider calls.

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test
.venv/bin/python -m evaluation.turn_benchmark --output metrics/phase4-local.json
.venv/bin/python -m evaluation.perception_integration --turns --turn-mode fixed \
  --output metrics/phase4-cloud.json
```

For the full matched replay, install `pyarrow==23.0.1` and use the Hindi validation Parquet from the linked LiveKit dataset revision. The benchmark reads only the selected audio into the turn analysis. No human recordings are sent to any API in this replay.

```sh
.venv/bin/python -m pip install 'pyarrow==23.0.1'
curl -fL --create-dirs \
  'https://huggingface.co/datasets/livekit/eot-bench-data/resolve/ca9d98a9686b920a2d8c9eb984224ba9be74e4dd/data/hi/validation-00000-of-00001.parquet' \
  -o metrics/phase4/hi-validation.parquet
.venv/bin/python -m evaluation.turn_benchmark \
  --human-parquet metrics/phase4/hi-validation.parquet \
  --smart-turn-model .native/smart-turn-v3.2-cpu.onnx \
  --output metrics/phase4-matched.json
```

[Evaluation and limitations](docs/evaluation.md#phase-4-conversational-turn-taking) · [Phase 5 event contract](ARCHITECTURE.md#phase-5-turn-and-cancellation-contract)

## Phase 5 simulated travel intelligence

Install the updated requirements and run the local browser app with the frozen recognizer and fixed 600 ms endpointing:

```sh
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m transport.server --asr-provider sarvam --endpointing fixed \
  --fixed-silence-ms 600 --travel-intelligence
```

In the [local browser app](http://127.0.0.1:8080/), wait for **Listening**. Say “Find flights from Pune Airport to Delhi Airport tomorrow.” Then say “Actually, three passengers, please.” The **Simulated travel result** panel shows the route, selected canonical IDs, date, passenger count, and mock offers. Asking for a train from Mumbai without naming a station should produce a clarification. All fares, availability, status and refund details are simulated. The tools cannot book, pay, or cancel.

The default resolver combines exact aliases, lexical matching and context. Pass `--experimental-phonetics` to enable eSpeak NG IPA matching when installed. To reproduce the regressions, 180-case text benchmark, and Cloud smoke:

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test
.venv/bin/python -m evaluation.travel_benchmark --output metrics/phase5-travel.json
.venv/bin/python -m evaluation.perception_integration --travel \
  --output metrics/phase5-cloud.json
```

The Cloud command needs Chrome, eSpeak NG, and the existing LiveKit and Sarvam credentials. It sends synthetic speech and makes live ASR calls. The text benchmark runs locally. [Evaluation and limitations](docs/evaluation.md#phase-5-travel-intelligence) · [Phase 6 structured result contract](ARCHITECTURE.md#phase-6-structured-result-contract)

## Phase 6 complete voice agent

Set `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, and `SARVAM_API_KEY` in `.env` using [.env.example](.env.example). Add `OPENROUTER_API_KEY` optionally for structured general-question response selection. The Sarvam account must have usable service credit for the live microphone path.

```sh
.venv/bin/python -m pip install -r requirements.txt
npm ci
.venv/bin/python -m transport.server --voice-agent
```

Open [the local browser app](http://127.0.0.1:8080/), click **Connect**, allow microphone capture, and wait for **Listening**.

1. Say “Find flights from Pune Airport to Delhi Airport tomorrow.” The response and offer cards are labeled simulated.
2. Say “Actually, three passengers, please.” The party size changes while the route and date stay in context. Try speaking during the first reply to interrupt it.
3. Start a fresh connection and say “Find flights to Delhi Airport tomorrow.” Expect a spoken origin clarification.
4. Say “Please reply in Hindi” to pin the room's response language, or start with `--response-language hi` or `--response-language hinglish`. The default uses transcript cues and the previous turn's language.

Use `--no-llm` for wholly deterministic replies. If `espeak-ng` is installed, a Sarvam TTS failure before any audio reaches playback can use a labeled local batch voice. Use `--no-local-tts-fallback` to disable it. This fallback supplies speech synthesis only. The live ASR provider and fixed 600 ms turn policy are unchanged.

Run the exact verification commands from the repository root:

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test
.venv/bin/python -m evaluation.voice_benchmark --output metrics/phase6-grounding.json
.venv/bin/python -m evaluation.voice_integration --output metrics/phase6-cloud.json
```

The final command uses headless Chrome and synthetic speech and makes paid Cloud requests. Add `--case barge-in` for only the interruption scenario. The local benchmark uses no APIs unless `--live` is passed. [Results and verification limits](docs/evaluation.md#phase-6-grounded-streaming-voice-agent)

## Phase 7 latency and reliability

Run the prototype with `.venv/bin/python -m transport.server --voice-agent`. The defaults use Sarvam provider-side VAD, fixed 600 ms conversational silence, an 1,800 ms transcript timeout and room-local TTS socket reuse. The browser still waits for **Listening** before the microphone-to-ASR path is ready.

The local matched benchmark runs without API calls. The Cloud comparison and direct TTS timing commands use the existing credentials and synthetic speech. The results include fresh provider availability, regressions and the settings behind each run. [Phase 7 report and commands](docs/latency_optimization.md)
