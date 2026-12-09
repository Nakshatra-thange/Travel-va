# Project conventions

- Preserve the Phase 1 transport baseline. Keep future features within their approved scope. For echo cancellation comparisons, keep browser noise suppression and AGC fixed.
- Use the supported public LiveKit SDK APIs. Keep RTC event handlers synchronous and move I/O or long-running work into managed async tasks.
- Preserve the SDK-delivered PCM and monotonic arrival time at the frame consumer boundary. Keep queues bounded and report missing measurements as absent. Preserve per-track sample offsets, the variable-length PCM chunk contract, and final SoXR drain.
- Keep credential values, JWTs, and microphone recordings out of logs, tests, and source control. Bind the prototype to loopback.
- Run the Python and JavaScript tests after transport changes. Distinguish simulated media from tests run with a real browser microphone and speakers.
