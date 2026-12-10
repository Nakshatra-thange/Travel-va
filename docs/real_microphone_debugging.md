# Real microphone reliability investigation

Phase 9 latency work stopped. The reported physical Pune–Bhopal failure is distinct from the synthetic benchmarks. No recording of the reported session was supplied, so the unexplained words cannot yet be attributed to speaker echo, another talker, or ASR.

## Confirmed causes and fixes

At `69c03ad`, the travel directory had no Bhopal city, BHO airport or requested Bhopal stations. Replaying the exact request as text reproduced the missing-destination failure in English and Hinglish. A bare unrecognized reply to a pending location could also become a separate intent clarification. That produced an avoidable clarification loop even when audio and ASR were bypassed.

The registry now has 165 airports, 154 cities and 18 stations. Exact city, airport and station identities remain distinct. Known city names are resolved in the chosen mode, and ambiguous or weak matches can request confirmation. Verified IDs include `city:pune`, `city:bhopal`, `iata:PNQ`, `iata:BHO`, `rail:BPL` and `rail:RKMP`. Romanized Bhopal variants `Bhoopal` and `Bhupal` resolve through the alias list. In a separate spelling check, `Bophal`, `Bhopel`, and `Bhopall` stayed unresolved and `Zzzunknown` produced no selection. These are text controls, not observed errors from the reported microphone session. [OurAirports public-domain data](https://ourairports.com/data/) · [Indian Railways station identifiers](https://indianrailways.gov.in/Railway_station_zone-category_wise_list.pdf)

A short reply now fills the pending location while preserving unrelated confirmed state. If several routes remain possible, the tool waits. The first attempted repair asks for the missing detail. The second is more specific. The third asks for spelled or typed input or a restart. Continued unresolved replies no longer repeat the same spoken prompt. A valid answer can still recover the slot. Candidate options require supporting matches. The typed diagnostic sends the exact text into the current turn and generation on the same dialogue and response path, with no speech or ASR requirement.

### Before and after with typed input

| Step | Before | After |
| --- | --- | --- |
| “I want to book a flight from Pune to Bhopal tomorrow.” | Origin PNQ, unresolved destination, clarification | PNQ → BHO, tomorrow, five simulated offers |
| “Mujhe kal Pune se Bhopal jaana hai, flight se.” | Origin PNQ, unresolved destination, clarification | PNQ → BHO, tomorrow, five simulated offers |
| “I want a flight from Pune.” | Asked for destination | Asked for destination, retained PNQ |
| “Bhopal.” | Asked about intent | Filled BHO, retained PNQ, asked for travel date |
| “Tomorrow.” | Asked for destination again | Searched the retained PNQ → BHO route |
| “Actually, make it three passengers.” | Still no destination | Kept route and date, searched for three passengers |
| Repeated unknown destination then “Start over” | Cycled through generic clarification | Bounded prompted repair, no search, then cleared route on restart |

These replays used the same fixed reference time and local mock. They establish travel-layer behavior, with no physical microphone inference. [Per-turn typed traces](../evaluation/results/microphone-typed-comparison.json)

## Capture and compare a short physical session

Record only when everyone within mic range consents. Start the loopback server and enable local recording. The browser checkbox grants consent for each new session. Clear it before connecting if you want a regular unrecorded session.

```sh
.venv/bin/python -m transport.debug_recording on --consent
.venv/bin/python -m transport.server --voice-agent
```

Open [the agent](http://127.0.0.1:8080/). Expand **Engineering diagnostics**, check the local recording consent box, click **Connect**, and grant microphone permission. Wait for **Listening**. Note the actual AEC, noise suppression and AGC values. Use a short separate connection per scenario and label its device and speaker configuration. Use a quiet room and avoid personal information. For a comparison with the typed control, submit the exact same request through **Send typed turn**.

Disconnect after the case, then stop the server to flush WAV headers and disable recording.

```sh
.venv/bin/python -m transport.debug_recording off
```

By default recordings are stored under the ignored `debug_recordings/` directory. Each session directory is private to the local account. `off` blocks new recordings. End the current session first to stop its capture. Existing files remain available locally. Delete the session directories when finished.

| File | Evidence |
| --- | --- |
| `browser_mic.wav` | Mono browser track sampled after browser processing and before LiveKit |
| `backend_received_pcm.wav` | SDK-decoded microphone PCM before SoXR |
| `resampled_pcm.wav` | Backend PCM before diagnostic masking |
| `asr_input_pcm.wav` | Exact PCM bytes from successful local ASR socket submissions, excluding unconfirmed sends |
| `agent_synthesized_audio.wav` | Agent PCM frames presented to the LiveKit source |
| `timeline.jsonl` | Server monotonic time, browser clocks for capture/playout events, audio offsets, VAD, raw ASR events, commits, playback, candidates, state, tools and replies |

Use the timeline to line up playback transitions with ASR windows. Browser and server monotonic origins differ. Browser wall time and local HTTP arrival provide alignment within scheduling and browser capture-block uncertainty. Sequence gaps identify dropped debug captures. If a reconnect changes the track or provider connection, use those boundaries before comparing. Use one short uninterrupted capture per provider test.

```sh
afplay debug_recordings/<session>/asr_input_pcm.wav
afplay debug_recordings/<session>/agent_synthesized_audio.wav
```

Normal dialog uses the configured hosted ASR and TTS even without recording. Uploading an existing recording for comparison requires separate authorization. When you explicitly consent to sending that file to providers, run:

```sh
.venv/bin/python -m evaluation.microphone_diagnostics \
  --audio debug_recordings/<session>/asr_input_pcm.wav --consent-provider-upload \
  --output debug_recordings/<session>/provider-comparison.json
```

The comparison hashes the PCM sent through the application stream, direct Sarvam realtime, Sarvam batch and the configured AssemblyAI adapter. The offline VAD-gated arm uses Silero with 320 ms of leading context and 800 ms of trailing context, replacing other audio with silence to preserve the timeline. Its input hash differs when masking changes samples. Inspect transcript words, route entities, latency and errors in the local JSON. A local Whisper model was not installed or evaluated.

## Physical acceptance matrix

Repeat silence and all applicable cases with headphones and laptop speakers, retaining browser defaults at first. Then repeat agent-only and double-talk with the diagnostic server command below.

| Case | Action | Pass condition |
| --- | --- | --- |
| Silence | Wait silently after connecting for 15 seconds. Repeat with ordinary room noise. | Zero new user turns. Note any nonempty provider partials or finals. |
| A | Speak the English Pune → Bhopal request with “tomorrow.” | PNQ → BHO, correct date, simulated results. |
| B | Speak the Hinglish Pune → Bhopal request above. | PNQ → BHO and correct date. |
| C | Say “I want a flight from Pune,” answer “Bhopal” alone, then answer “tomorrow.” | Pending destination filled and PNQ kept. No dispatch until date is known. |
| D | Say “Actually, make it three passengers.” | Count changes to three and the route and date stay intact. |
| E | Start a reply with the typed input, then stay silent while the agent speaks. | No extra committed turn, false interruption or ASR match to agent speech. |
| F | Speak a valid correction during active full-duplex playback. | Previous generation retires and correction keeps unrelated slots. |

```sh
.venv/bin/python -m transport.server --voice-agent --diagnostic-half-duplex
```

Half-duplex substitutes PCM silence during agent playback to preserve sample timing and suppresses conversational use of recognition and VAD evidence in that interval. This mode disables audio barge-in during playback. Use it as an echo isolation control, never as a pass for F. The normal mode retains full-duplex behavior. By code inspection, the backend listens to the authorized browser identity’s microphone-source track and does not subscribe its own published response into ASR. A physical echo can still enter that microphone through the air.

For each turn, compare reference words with the raw ASR final and committed text. Record the capture path, browser processing settings, VAD, intent, slots, candidates, tool result, reply, start/commit/playback times, pass/fail and first failing stage. An agent-only recording with overlapping response content in `asr_input_pcm.wav` would supply acoustic evidence. A correct direct final with a wrong application turn would point toward integration instead.

## Automated evidence and outstanding checks

Three seconds of digital silence and three seconds of deterministic synthetic background noise each sent 48,000 samples per arm. Sarvam application streaming and the offline VAD-gated control returned zero nonempty partials and finals in these four runs. Silero yielded zero positive windows. These controls establish neither physical room noise behavior nor echo rejection. [Negative-control results](../evaluation/results/microphone-negative-controls.json)

The generated English request also passed one isolated Chrome and LiveKit Cloud check after fixing a recorder metadata collision found by the first attempt. The second run committed the exact Pune–Bhopal transcript, dispatched PNQ → BHO, produced simulated offers and decoded audio. All five WAV streams and playback markers were captured. The backend received 1,210,080 samples at 48 kHz. SoXR produced 403,360 samples at 16 kHz, all submitted to ASR. Browser recording is a separate application tap and ended with a different sample count. [Synthetic capture verification](../evaluation/results/microphone-synthetic-check.json)

No physical microphone recording was consented and obtained in this run. Real-user acceptance A–F, physical echo and same-human-PCM provider comparison remain pending. There is no evidence here for changing providers. Real speaker behavior remains the release concern, and latency optimization remains stopped.
