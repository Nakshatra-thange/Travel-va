# Project conventions

- Preserve the Phase 1 transport baseline. Keep future features within their approved scope. For echo cancellation comparisons, keep browser noise suppression and AGC fixed.
- Use the supported public LiveKit SDK APIs. Keep RTC event handlers synchronous and move I/O or long-running work into managed async tasks.
- Preserve the SDK-delivered PCM and monotonic arrival time at the frame consumer boundary. Keep queues bounded and report missing measurements as absent. Preserve per-track sample offsets, the variable-length PCM chunk contract, and final SoXR drain.
- Keep credential values, JWTs, and microphone recordings out of logs, tests, and source control. Bind the prototype to loopback.
- Run the Python and JavaScript tests after transport changes. Distinguish simulated media from tests run with a real browser microphone and speakers.

- Preserve continuous 16 kHz PCM for ASR even during silence. Keep sample-clock VAD activity separate from provider transcript finalization and conversational turn policy.
- Preserve raw provider transcripts. Normalize deterministically without translation, transliteration, entity substitution, or numeric correction. Label recorded and synthesized evaluation data separately.
- Keep paid provider runs opt-in. Use the synthetic benchmark cache to avoid repeat charges, and omit live transcript text and audio from server telemetry.
- Preserve the original Phase 3 transcripts and scores. Report raw, normalized and ICU-aligned scores separately, and treat the bounded number parser as evaluation-only.
- Keep natural recordings in a private ignored directory. Obtain explicit recording consent, keep held-out prompts separate, and avoid sending natural audio to providers during synthetic experiments.

- Keep conversational turns on the delivered 16 kHz sample clock. Provider finals are recognition segments. Only the turn manager can commit a user turn.
- Scope turn and playback work to room, track and generation. Retire stale model, ASR and playback events on replacement or disconnect. Keep playback cancellation separate from conversational commit callbacks.
- Keep ASR continuous during playback. Treat repair markers as evidence and retain original transcript text. Avoid live transcript text and audio in telemetry.
- Report barge-in detection and cancellation separately. Distinguish server queue cancellation from audible browser cutoff, and digital replay from physical echo testing.

- Keep travel entity and slot normalization downstream of the committed-turn interface. Preserve ASR transcript evidence and represent city, station and airport as distinct entities.
- Clarify unresolved required slots and validate canonical IDs before tool execution. Use timezone-aware reference dates and integer paise for simulated fares.
- Reject stale generations before surfacing results. Keep travel tools simulated, read-only and explicitly labeled in diagnostics and future response text.

- Ground spoken and displayed travel facts in the current validated tool response. Keep numeric normalization deterministic and simulated-data disclosure explicit.
- Keep hosted plans schema-bound and separate from business logic. Cancel stale planner, TTS and playback work on generation changes, and distinguish queued PCM from browser decoding and physical output.

- Preserve the fixed 600 ms conversational baseline and treat provider VAD changes and transcript timeouts as separate controls. Log sample-clock positions and monotonic stage durations separately. Report browser-decoded PCM independently of server publication and queue clearance.
- Keep speculative searches behind explicit configuration. Use committed input for publication and require a current generation and identical validated request before draft reuse. Keep room TTS sockets and warmup tasks bounded and stop retrying a room's known provider billing failure.

- Keep travel-provider availability, schedules, tracking and simulated quotes distinct. Never fill missing live fields with mock values. Keep authenticated capability smoke runs separate from routine tests and preserve historical evaluation files.
