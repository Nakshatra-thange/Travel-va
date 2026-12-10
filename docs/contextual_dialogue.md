# Contextual dialogue

The previous dialogue reducer treated a change of classified intent or a newly mentioned route as a reason to rebuild the journey. A correction containing “a flight” could therefore clear a confirmed date. A request mentioning both flights and trains became a generic fare comparison with no independent route for either mode. The pending-slot logic then tried to resolve phrases such as “the same Mumbai” as new place names.

## State and updates

Each session maintains confirmed slots, unresolved evidence, candidate lists, dates, the current results generation, and previously confirmed airport and station choices. Snapshot diagnostics report each slot's status, evidence, last updated turn, and canonical identifier where applicable. The reducer carries over unchanged fields, records updates, and invalidates a location selection when its city no longer matches. Explicit clearing removes the constraint. A separate-journey request starts fresh and leaves a bounded previous-journey reference. Starting over clears the session's journey memory.

Deterministic updates cover common corrections, acknowledgements, same-date references, relative dates, party counts, and pending selections in English, Hindi and Hinglish. Partial days use the established month and year in Asia/Kolkata. If the month is missing, the assistant asks for it and retains the day. Close but uncertain station matches are offered as confirmations.

The existing OpenRouter Gemini 2.5 Flash-Lite adapter handles unresolved contextual wording when credentials are configured. It receives the committed utterance, canonical journey, pending question and candidates, up to four recent turns, and the IST reference date. It returns a strict structured proposal. Deterministic validation accepts a location change only when exact registry evidence appears in the current utterance and a role cue or pending question supports it. Clear operations and travel dates use deterministic validation. The hosted adapter has a three-second outer deadline. Cancellation and generation checks prevent superseded results from being applied. Use the existing `--no-llm` flag to omit hosted interpretation.

Comparison builds one validated request per mode with shared cities, travel dates, party and applicable budget. It reuses a previously confirmed airport or station for the same city, or asks for a mode-specific selection if required. Both requests use the existing read-only provider dispatcher. Flight and rail results retain separate provenance in the existing result cards. Duration summaries use returned schedules. Lowest-price comparisons require comparable fares from both sides. The system discloses simulated prices and unavailable live fares.

## Frozen replay

The 50 conversations include 40 development cases, the reported exchange and acceptance script, and eight held-out conversations. Expected states and dispatches were frozen before implementation. Both runs used the same labeled turns, fixed reference of 10 December 2026 and deterministic mock inventory. The hosted interpreter was disabled for both. [Frozen cases](../evaluation/contextual/cases-v1.json) · [Baseline traces](../evaluation/contextual/baseline-v1.json) · [Updated traces](../evaluation/contextual/updated-v1.json)

| Metric | Baseline `df730d0` | Updated |
| --- | --- | --- |
| Joint goal accuracy on labeled slots | 90/115 | 115/115 |
| Slot preservation | 171/187 | 187/187 |
| Context reference resolution | 14/26 | 26/26 |
| Corrections | 16/28 | 28/28 |
| Unnecessary clarifications | 13/105 | 0/105 |
| Necessary clarification recall | 5/10 | 10/10 |
| Incorrect dispatches among dispatching turns | 4/70 | 0/88 |
| Turns with missed expected dispatch | 19 | 0 |
| Complete conversations, development | 27/40 | 40/40 |
| Complete conversations, reported and acceptance | 0/2 | 2/2 |
| Complete conversations, holdout | 5/8 | 8/8 |
| Mean turns per successful scripted conversation | 2.00 | 2.30 |

The mean above describes completed scripts of different lengths. The replay does not estimate the number of turns a person would need in an unscripted session. It tests post-transcript state transitions and dispatches rather than microphone or recognition performance.

## Connected verification

The full local regression suites passed 129 Python and 8 JavaScript tests.

- One hosted contextual call applied “Let's leave out of Mumbai” in 1.72 seconds and retained Bhopal and December 15. This measures one call, so no latency percentile is reported.
- One authenticated Mumbai–Delhi comparison returned 12 published Aviationstack flight schedules and one RailRadar train schedule for 11 December 2026. Neither provided fares, and the reply withheld a price comparison.
- Chrome fixtures at 1440 and 390 pixels verified the two source-labeled result groups and collapsed historical results. Physical microphone and speaker behavior was outside this verification. [Connected smoke evidence](../evaluation/contextual/connected-smokes-v1.json)

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.contextual_dialogue --output /tmp/contextual-dialogue.json
```
