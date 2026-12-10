# Travel Voice — Engineering Challenges & Limitations

An honest record of problems encountered while building and evaluating a multilingual travel voice agent. **“Addressed” means the documented failure was mitigated or reproduced successfully—not that the entire class of failure has been eliminated.** Results from synthetic, typed and physical-microphone tests are deliberately kept separate.

## 1. Challenges encountered and addressed

### 1. Losing the first words of a request
**Problem:** A browser session could send audio before the Sarvam streaming connection was ready; one test lost the opening words despite local sample accounting.

**What changed:** Session readiness and startup buffering were tightened, and the UI waits for **Listening**. Paced Cloud retries recovered the opening words; audio spoken before track publication is still not guaranteed to be captured.

### 2. Noise suppression made some transcripts worse
**Problem:** RNNoise improved one fan-noise condition but worsened recognition under traffic and competing speech. Cleaner-looking waveforms did not necessarily mean lower WER.

**What changed:** Browser processing became configurable and backend RNNoise defaults off. The setting was chosen from matched ASR ablations rather than waveform metrics alone.

### 3. ASR vocabulary bias introduced false locations
**Problem:** Broad hotword lists increased recognition of some expected place names but also inserted unrelated entities.

**What changed:** Global keyterms were disabled by default. The agent relies instead on contextual entity resolution and confirmation when uncertain.

### 4. Faster turn-taking interrupted unfinished speech
**Problem:** Aggressive endpointing cut users off at mid-sentence pauses; adaptive and semantic approaches did not beat a simple rule on the selected Hindi replay.

**What changed:** The prototype selected a fixed **600 ms** silence policy, with separate ASR-final evidence and interruption handling. It reduced false cutoffs in the measured human Hindi subset, not in all difficult pauses.

### 5. Late ASR finals caused repeat requests
**Problem:** The turn manager sometimes committed an incomplete partial while the correct final transcript arrived later. Users were asked to repeat sentences they had already said.

**What changed:** Transcript revisions were kept separate from committed turns, startup buffering was added, and a bounded **320 ms** pending-final grace was tested. Late finals remain a known failure mode.

### 6. Indian city, airport and station names were confused
**Problem:** Similar aliases, code-switching, “Mumbai airport,” and names such as Bhopal Junction could be recognized incorrectly or fail registry lookup.

**What changed:** Exact aliases, RapidFuzz matching, contextual reranking, airport/station IDs, and targeted candidate confirmations were introduced. Bhopal and Mumbai coverage and spoken-confirmation handling were expanded. Recognition remains imperfect.

### 7. One-word answers lost the earlier journey
**Problem:** Replies like “Bhopal Junction,” “yes,” or “15th of December” could be parsed as standalone incomplete requests instead of answers to a pending question.

**What changed:** Pending-slot answers and confirmations are interpreted against the current dialogue state, preserving unrelated origin, destination, date and passenger slots. Regression tests now cover short answers.

### 8. Switching trains and flights erased context
**Problem:** A request such as “what about trains?” sometimes reset the route or date, and “the same Mumbai” was treated as a new place to resolve.

**What changed:** The dialogue reducer was changed to apply incremental **SET / KEEP / CLEAR**-style updates and mode-specific station/airport selection while retaining shared journey fields. Frozen text dialogue replay improved, though natural audio still exposes edge cases.

### 9. Route corrections returned stale results
**Problem:** “Mumbai to Bhopal” was previously parsed as only “Bhopal”; the reducer preserved the old Pune origin and dispatched a fresh, incorrect Pune–Bhopal search.

**What changed:** The latest local investigation traced this to route extraction and fast-path interpreter bypass. The reported fix makes explicit origin changes invalidate the old station, binds results to immutable route snapshots, and rejects stale or mismatched generations. The local report says typed and browser checks passed; physical microphone re-verification was not included.

### 10. Provider failures were mistaken for conversation failures
**Problem:** Rate limits, subscription restrictions, no matching pages and timeouts could all look like “the provider is busy” or simply produce no itinerary.

**What changed:** Live provider adapters distinguish verified schedule/tracking information from mock offers, label incomplete coverage, bound retries and avoid silently substituting mock fares. No results means *no matching records returned from the checked pages*, not proof that travel is impossible.

### 11. TTS fallback and verbose responses hurt the experience
**Problem:** A local fallback sounded robotic, and long spoken descriptions made a travel search feel slower. Hosted synthesis could fail before or after streaming began.

**What changed:** Short grounded spoken summaries were separated from detailed visual cards, the local eSpeak fallback became opt-in, and the text response stays visible when speech fails.

### 12. Latency experiments did not reliably improve task success
**Problem:** Lowering silence thresholds, adding speculation or preconnecting TTS helped certain stages but sometimes increased early cutoff, provider failures or overall response delay.

**What changed:** The project measured stage-by-stage timing and kept speculative execution off by default. Successful synthetic Cloud response onset reached a **2.23-second median** in a small later cohort; **1.5 seconds was not established**.

### 13. Component tests hid end-to-end failures
**Problem:** Grounding, parser and playback checks passed while full synthetic spoken requests still failed due to recognition, finalization, or state errors.

**What changed:** The project added frozen holdouts, oracle-transcript comparisons, first-failing-stage attribution, recorded replay and an evaluation dashboard. Earlier failures are retained rather than overwritten by improved scores.

## 2. Limitations that remain

- **Code-switched speech remains difficult.** Independent human Hinglish WER was **48.02%** on a 20-recording lecture subset. It is not a representative estimate for every Indian travel caller.
- **ASR finals can arrive too late or incomplete.** A valid utterance can still trigger a repeat question or miss a crucial origin, station or number.
- **Conversational state is not universally robust.** Real conversations can contain ambiguous corrections, restatements, return journeys, mode switches and pending clarifications that the frozen tests do not cover.
- **Real microphone behavior is less validated than synthetic Chrome tests.** Accent variation, speakers playing into the mic, room echo and interrupted audio still need consented physical trials.
- **Barge-in timing is not the same as audible cutoff.** Cancellation and queue-clearance times were measured, but human-perceived speaker cutoff and echo rejection were not comprehensively benchmarked.
- **Latency is above the stretch target.** The later **2.23 s** median only covers successful turns in a small synthetic cohort, not all turns or tail latency; a stable **1.5 s** response has not been demonstrated.
- **Live APIs are not booking engines.** RailRadar and Aviationstack provide limited timetable/tracking views. They do not establish live seats, ticket fares, ticket purchase or cancellation/refund fulfillment.
- **Provider coverage is incomplete.** A zero-result response may reflect a filtered or partial page, API plan restrictions, quota exhaustion, or an unsupported date/route—not actual unavailability.
- **Mock inventory is fabricated for testing.** It is explicitly labeled; prices, availability and durations in mock mode must never be presented as real-world offers.
- **Location coverage is finite.** Some regional aliases, station codes and ASR phonetic confusions require manual clarification; fuzzy matching must not silently change a city.
- **Numerical and date semantics need broader spoken testing.** Currency, passenger counts, station choices, “same date,” month inheritance and code-switching have failure modes beyond text-only tests.
- **Optional hosted contextual reasoning is not a guaranteed fix.** It adds latency and schema/routing failure paths; some frozen dialogue improvements were measured with the LLM disabled.
- **Small, heterogeneous evaluations limit generalization.** The 500-case inventory combines different component suites; the initial **2/10** and later **4/6** Cloud results are separate cohorts and should not be combined into one accuracy figure.
- **Operational readiness remains incomplete.** No comprehensive sustained-concurrency, cost-under-load, privacy/deletion, observability, abuse prevention or production authentication assessment has been completed.
- **No actual bookings or transactions.** The system is a research prototype for finding and discussing travel information, not a transactional assistant.

## References

[Architecture](../ARCHITECTURE.md) · [Evaluation history](evaluation.md) · [ASR investigation](asr_investigation.md) · [Turn-taking and dialogue benchmarks](evaluation.md#phase-4-conversational-turn-taking) · [Contextual dialogue](contextual_dialogue.md) · [Reliability rescue](reliability_rescue.md) · [Provider capabilities](real_travel_integration.md) · [Latency experiments](latency_optimization.md)

**Interpretation:** Local regression passes establish that specified cases work; they do not prove robust performance on unseen natural speech.
