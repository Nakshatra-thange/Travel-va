# Phase 8.1 targeted reliability rescue

Baseline checkpoint `076ef03`. The six new representative cases were frozen at `fb59da6` before execution. The archived Phase 8 results and recorded demo remain available.

## First failing stage

The eight failed Phase 8 holdout scenarios each produced microphone frames and decoded browser audio. The historical archive records ASR final timestamps and the committed text, including whether it was a partial. It does not retain every raw partial revision, the text of discarded finals, or a raw waveform. The timing data can identify missed deadlines, but cannot establish that every late final would have been correct. The local oracle uses the reference text for each full conversation and the same parser, registry, dialogue and mock tool. The committed-text control uses the historical turn reason and partial flag, with a fixed calendar reference. Neither control measures transport or audio.

| Scenario | First task-relevant failure | Evidence |
| --- | --- | --- |
| Evening Mumbai–Hyderabad flight | ASR finalization | A partial committed and triggered a repeat. The final arrived 252 ms later. The oracle passed. |
| Hindi Delhi–Bengaluru flight | Slot extraction | Both transcript variants included the requested route. The destination captured “के लिए …” and the verb. It stayed unresolved until the parser fix. |
| Hinglish Bengaluru–Kolkata flight | Slot extraction | The final omitted the spoken “Airport,” but Kolkata in air mode sufficed after removing the trailing “की.” The original parser passed “Kolkata की” into entity resolution. |
| Jaipur–New Delhi train | ASR recognition | The finalized input contained “Jyväskylä to New York.” The oracle resolved both stations and passed. |
| Missing departure date | ASR finalization | “Yes” committed as a partial before a final arriving 250 ms later. The oracle asked for the date. |
| Invalid PNR | ASR finalization | “The next” committed as a partial 160 ms before the final. The oracle asked for the PNR. This row also has a frozen label mismatch between the expected tool name and the domain intent name. |
| Mumbai flight with correction | ASR recognition | The initial final omitted Mumbai. The assistant asked for origin and did not run a search. The correction also committed a partial 64 ms before its final. |
| Pune flight with interruption | ASR finalization | Both turns committed partials, then received finals 237 ms and 215 ms later. Playback retirement succeeded but the new travel task did not. |

Primary failures were **4 ASR finalization, 2 ASR recognition and 2 slot extraction**. No case first failed at transcript concatenation, entity candidate ranking, intent classification, dialogue state, tool execution, rendering or playback. For the separate Phase 8 live demo recheck, all three failures followed a late final. The finals arrived approximately 1,053 ms after the correction commit, 327 ms after the origin clarification commit and 269 ms after the interruption correction commit. These demo rows are separate from the eight-case attribution counts.

## Fixes

- Route parsing now stops at Hindi and Hinglish travel constructions such as “के लिए,” “की flight” and “train dikhao.” It also strips the leading “the” from “the day after tomorrow” at the route boundary and recognizes “yesterday” as an invalid past departure. Canonical entity validation and abstention stay in place.
- The travel turn manager gives a pending partial or uncovered resumed segment up to **320 ms** beyond the existing **1,800 ms** deadline for its final. The **600 ms** conversational silence rule is unchanged. The bound still ends in clarification if usable evidence never arrives. A final-only turn with complete evidence takes the original path.
- The accumulator preserves raw history and does not merge interim guesses into a final. The retired sample floor and generation checks still reject late evidence after commitment. There was no confirmed startup-loss or duplicated-segment bug to justify a transport change.
- Gemini extraction was left out. The observed downstream defect was deterministic, and unavailable locations and numbers still require the existing clarification path.

## Local post-fix verification

| Test | Historical or pre-fix | Post-fix replay |
| --- | ---: | ---: |
| Oracle reference transcript | 8/10 | 9/10 |
| Historical committed ASR input | 2/10 | 4/10 |
| Travel text requests | 21/30 | 30/30 |
| Multi-turn text conversations | 13/20 | 19/20 |
| Ambiguity and failure cases | 16/18 | 17/18 |

The same committed input now passes both multilingual route failures. No incorrect tool dispatch occurred in either local control before or after the fixes. Correct clarification slots stayed 3/3 with the oracle and 1/3 on historical committed ASR. All six new frozen cases passed with reference transcripts. The remaining oracle mismatch is the frozen PNR label `get_pnr_status`, while the application correctly identifies intent `check_pnr_status` and asks for the invalid PNR. The remaining dialogue mismatch expects ₹1,200 for “12000 rupees.” The remaining challenge expects the destination prompt when both the origin city and destination are unresolved. The system asks for the origin station and makes no tool call. Frozen labels and denominators remain unchanged.

[Pre-fix oracle and committed text](../evaluation/results/phase81-before.json) · [Post-fix text controls](../evaluation/results/phase81-after.json) · [Text replay](../evaluation/results/phase81-text-replay.json) · [Frozen unseen scenarios](../evaluation/final/rescue-unseen-v1.json)

## Cloud evaluation

The first Cloud replay process aborted after a LiveKit native SDK panic waiting for the room-ready callback. The partial event log includes a synthesis timeout and a session timeout. It cannot establish the eight-case success rate. The harness now runs each scenario in its own process and records SDK or worker failures in the denominator. Browser transcript polling preserves the partial and final strings that were observed during each synthetic run. It can miss revisions between polls. No production transcript logging was added. [Interrupted attempt](../evaluation/results/phase81-interrupted-attempt.json)

The isolated post-fix Cloud replay passed **4/8** cases that had all failed in Phase 8. Recovery included the evening search, both Hindi and Hinglish routes, and the missing-date clarification. Three of six search scenarios and one of two clarification scenarios passed. No incorrect tool requests were observed on the annotated intent, tool and slot checks. The four passing turns reached decoded audio in **2.23 s P50 / 2.41 s P95**. Failed scenarios with decoded audio measured **2.34 s P50 / 5.00 s P95** across five turns.

The remaining replay failures were two late-final cases, a PNR recognition error and an interruption scenario where cancellation and the corrected route succeeded before a synthesis timeout. One late-final case also had a synthesis timeout. The strict replay passed 9/10 browser-decoding checks and 8/10 synthesis-lifecycle checks. All passing replay and unseen turns finalized within the original deadline. The regression test verifies the 320 ms grace path, while these Cloud runs establish no task-success gain attributable solely to the grace. The repeated multilingual route failures were separately recovered using the same historical committed transcripts. The 4/8 rate applies only to the eight previously failed scenarios. [Post-fix Cloud replay](../evaluation/results/phase81-cloud-replay.json)


The new frozen Cloud cohort passed **4/6** scenarios, including **3/5** search scenarios and **1/1** expected clarification. Browser audio decoded on **7/7** turns, and no incorrect tool request passed the annotated checks. Among the four passing turns the browser onset was **2.23 s P50 / 2.34 s P95**. Cases with audio but a failed task measured **3.78 s P50 / 7.11 s P95** across three turns. The small sample limits tail interpretation.

The afternoon request showed why stable partials should remain provisional. The browser observed “I mean, friends,” before the final became the correct route and time preference. That correct final arrived **1.05 s after** the bounded repeat commit. Raising the short grace to cover that case would go beyond the six earlier measured misses. On the correction case, the second transcript, passenger count and tool request were correct. Playback decoded audio before a synthesis response timeout. Both failures are retained. [Unseen Cloud traces and observed recognition](../evaluation/results/phase81-cloud-unseen.json)

In the passing day-after-tomorrow case, the browser observed several repeated “buy a nice clothes” partials before the final supplied a correct travel request. The Hindi train case also gained both full station names only in the final. These observed polls offer no basis to splice words from a stable partial into a provider final. There was no confirmed overlapping-segment or startup buffering defect in the inspected paths. The LiveKit SDK documents a per-signal-attempt timeout and its room-ready handshake. The native panic was not reproduced under a controlled timeout, so the application connection flow stays unchanged. [LiveKit Python room API](https://docs.livekit.io/reference/python/livekit/rtc/room.html)


The separate known-prompt demo replay passed **1/3**, up from **0/3**. The missing-origin clarification met the strict checks. The standalone correction still committed incomplete speech and asked for repetition. The interruption cancelled the old generation and the next tool request reflected three passengers, but the next synthesis stream failed after browser audio began. All five demo turns decoded audio, and no incorrect tool dispatch was observed on the annotated fields. The recorded demo remains the repeatable demonstration. [Known-prompt demo replay](../evaluation/results/phase81-cloud-demo.json)

## Verification

The full regression suite passed **97 Python and 5 JavaScript** tests. Phase 5’s text replay preserved intent accuracy, slot F1, dialogue score and tool failure-handling score. Frozen grounding still passed **42/42** with **17/17** numeric speech cases. The recorded browser demo remains available.

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.reliability_rescue oracle --output /tmp/voice-after-oracle.json
.venv/bin/python -m evaluation.reliability_rescue text --output /tmp/voice-text-replay.json
.venv/bin/python -m evaluation.reliability_rescue oracle-unseen --output /tmp/voice-unseen-oracle.json
.venv/bin/python -m evaluation.reliability_rescue cloud-replay --output /tmp/voice-cloud-replay.json
.venv/bin/python -m evaluation.reliability_rescue cloud-unseen --output /tmp/voice-cloud-unseen.json
.venv/bin/python -m evaluation.reliability_rescue cloud-demo --output /tmp/voice-cloud-demo.json
.venv/bin/python -m transport.server --replay
```

Cloud commands probe credentials once per cohort, use synthetic input, and can incur provider charges. They use hosted synthesis directly for comparability with Phase 8. The normal demo retains the existing local synthesis fallback. Open the [evaluation dashboard](http://127.0.0.1:8080/evaluation) or [recorded demo](http://127.0.0.1:8080/replay) after starting the server. No physical microphone or acoustic cut-off testing was performed.
