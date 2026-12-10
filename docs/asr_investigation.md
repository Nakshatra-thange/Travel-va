# Phase 3.1 ASR investigation

## 1–2. Fixture and metric audit

**Hypothesis.** The high legacy WER includes scoring effects and atypical pronunciations in the synthetic corpus.

The audit recomputed every original result from the same cached outputs and kept all 48 examples. There were 16 English, 16 Hindi and 16 Hinglish clean synthetic utterances. The renderer was eSpeak NG 1.52.0 with Indian English for English and the Hindi voice for both Hindi and Hinglish. Native file duration ranged 2.30–5.92 s. All 48 files were 22.05 kHz mono PCM16 with zero clipped samples. RMS ranged 0.083–0.108 of full scale, peak 0.634–0.896, and trailing silence 385–387 ms at an absolute −50 dBFS sample threshold. No file showed an audio-level truncation flag. These checks cannot establish whether every word was spoken as intended. Generator phoneme traces are reproducible but are not a perceptual listen. All 16 Hinglish cases showed an explicit eSpeak phonemization-language switch. They do not represent natural code switching.

The existing scorer was an in-house edit-distance implementation, not JiWER. Explicit backtrace and manually calculated cases verified its micro-aggregated word and space-free character totals. Empty hypotheses count as deletions. Empty references contribute insertions and zero denominator. The new script-aligned view applies ICU Devanagari-to-Latin plus Latin-to-ASCII on both sides. It does not solve colloquial Romanized spelling variation, schwa deletion, or transcription substitutions. All preceding transcripts, fixtures and metrics remain unchanged.

| Original corpus | Raw WER / CER | Normalized WER / CER | Script-aligned WER / CER |
| --- | --- | --- | --- |
| All 48 | 43.63% / 35.61% | 38.21% / 33.49% | 38.32% / 19.98% |
| English | 6.52% / 2.45% | 5.80% / 1.57% | 5.80% / 1.57% |
| Hindi | 66.38% / 74.13% | 63.79% / 73.25% | 61.83% / 38.34% |
| Hinglish | 65.22% / 38.53% | 51.30% / 34.10% | 49.60% / 21.77% |

Script mismatch is verified in 21 cases and accounts for substantial CER inflation. Two cases have identical space-free normalized strings despite word errors. The residual Hindi and Hinglish WER stays high after script alignment. A bounded evaluation-only number parser recognizes documented English/Hindi forms and a few Romanized count words in context. It scores the ordered written values, without rewriting hypotheses. Its limited coverage remains visible in the per-utterance output. Legacy exact-written numeric coverage and the new semantic approximation can have different target denominators. The new aggregate estimate is 76% and exact entity recall remains 62.07%. No paid calls were used for the audit. No production corpus was altered. [Per-utterance audio and edit details](../evaluation/results/phase31/audit.json) · [Listening review](../evaluation/results/phase31/listening-review.json)

## 3. Provider controls and browser transport

**Hypothesis.** Streaming packetization or backend preprocessing accounts for most recognition errors.

On nine matched cases, all four routes returned finals without errors. REST used Saaras v4 with multipart WAV, code-mixed output and automatic language selection. It is a prerecorded decoding control, with different segmentation. Streaming used Saaras v4, automatic language detection, code-mixed finals, fast partials, 100 ms PCM packets, and matched leading/trailing silence. The direct-to-16 kHz route changed only the resampling path relative to the matched PCM streams. Both direct and application streaming fed the latter at the same real-time cadence.

| Route | Normalized WER | CER | Entity recall | Bounded numeric accuracy |
| --- | ---: | ---: | ---: | ---: |
| Sarvam REST | 45.59% | 36.42% | 50.0% | 40.0% |
| Direct streaming, direct-to-16 kHz conversion | 51.47% | 36.72% | 50.0% | 60.0% |
| Direct streaming, exact pipeline PCM | 45.59% | 36.42% | 50.0% | 60.0% |
| Application streaming, exact pipeline PCM | 45.59% | 36.42% | 50.0% | 60.0% |

The exact-PCM pair produced identical final text for all nine clips. Direct conversion did not improve WER or critical metrics, so there was no evidence to justify changing SoXR quality. The separate browser control injected the same three source fixtures through Web Audio and then used real LiveKit/WebRTC and Sarvam, with browser enhancement switches off. All three produced partials, finals and exact local callback sample accounting. In the English run the Sarvam connection took 2.20 s, the local queue reached 22 packets, and the first words were absent despite local send accounting. The association does not prove the provider discarded audio or identify an acoustic cause. [Provider controls and packet evidence](../evaluation/results/phase31/direct.json)

## 4. Sarvam configuration

**Hypothesis.** Output mode and language selection explain much of the gap on identical PCM.

With 9 matched clips and keyterms/RNNoise off, automatic code-mixed finals with fast partials reached 45.59% WER, 50% entity recall and 60% bounded numeric accuracy. Native-script finals reached 50.00% WER, 50% recall and 80% numeric accuracy. Romanized output reached 60.29% normalized WER and 49.30% script-aligned WER. Known-language native decoding reached 44.12% normalized WER, but entity recall fell to 33.33%. Its language was selected from the known synthetic labels for English and Hindi. Hinglish remained auto. This is an oracle condition. Balanced partials left WER unchanged and increased median first-partial time from 1,064 to 2,061 ms. The mode affects final formatting and can change numeric representation, but the residual errors rule out a script-only explanation. [Configuration measurements](../evaluation/results/phase31/sarvam-config.json)

## 5–6. AssemblyAI integration and matched trials

AssemblyAI's current 3.7 Realtime Agent supports English and Hindi, automatic language detection, and native mid-utterance code-switching across the documented 32 languages. The adapter uses 16 kHz little-endian PCM16 binary messages paced at audio time. A terminal remainder below the provider's 50 ms minimum is zero-padded on the wire. Partials and finals use `Turn.transcript` and `end_of_turn`; duplicate finals are filtered by stable turn order. The adapter requests a final endpoint at explicit shutdown when a partial is active, then sends `Terminate`. Session duration, including silence, drives AssemblyAI's bill. Sarvam reports billed audio seconds. Both providers share bounded buffering and controlled reconnect. The browser selects exactly one provider per server process. [AssemblyAI model/language documentation](https://www.assemblyai.com/products/streaming-speech-to-text) · [Protocol](https://www.assemblyai.com/docs/streaming/message-sequence)

**Hypothesis.** A multilingual alternative improves critical accuracy and reliability on the same clips. The initial 9+9 matched run produced the following.

| Condition | Finals / clips | Provider errors by case | WER | Entity recall | Numeric accuracy |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sarvam clean | 9/9 | 0 | 45.59% | 50.00% | 60.00% |
| AssemblyAI clean | 7/9 | 3 | 58.82% | 16.67% | 20.00% |
| Sarvam fan 10 dB | 9/9 | 0 | 61.76% | 0.00% | 40.00% |
| AssemblyAI fan 10 dB | 2/9 | 7 | 88.24% | 0.00% | 20.00% |

Missing finals count as all deletions in these operating-point figures. The clean paired micro-WER difference was +13.24 percentage points for AssemblyAI, with a descriptive paired bootstrap interval of −5.56 to +38.24 points. Startup and provider finalization failures confound an accuracy-only interpretation, particularly for the fan condition. Some AssemblyAI failures arose after a final, which explains why error counts and final counts can overlap. This sample provides no basis for a universal provider ranking. Initial browser tests displayed AssemblyAI partials but did not verify reliable live finalization. [Initial matched report and per-language outcomes](../evaluation/results/phase31/providers.json)

## 7. Audio ablation

**Hypothesis.** RNNoise improves recognition across typical travel noise. Three matched clips per condition used deterministic fan-like, amplitude-modulated traffic-like and competing public speech mixtures. SNR was measured on the actual mixed input, before backend processing. The output SI-SDR aligns the clean waveform and output over the source interval, with an estimated 320-sample compensation for RNNoise. Neither the data nor the alignment reproduces a physical room.

| Noise | WER off → RNNoise | SI-SDR off → RNNoise | Observation |
| --- | ---: | ---: | --- |
| Fan-like, 20 dB | 58.33% → untested | 20.73 dB → untested | Context control |
| Fan-like, 10 dB | 62.50% → 54.17% | 10.73 → 13.77 dB | Entity recall improved from 0/3 to 1/3 |
| Traffic-like, 5 dB | 54.17% → 62.50% | 4.97 → 12.22 dB | Written-value matching by the bounded numeric scorer fell from 2/3 to 1/3 |
| Competing speech, 0 dB | 79.17% → 83.33% | −0.05 → 1.40 dB | Numeric matching improved from 1/3 to 2/3; entity recall stayed 0/3 |

The hypothesis was supported only for this fan-like subset. An improved waveform metric did not guarantee improved ASR. The browser injection used a WebAudio-generated track and bypassed device capture processing, so browser WebRTC suppression accuracy remains unevaluated. No resampling preset change was justified by the direct controls. [Ablation details](../evaluation/results/phase31/ablation.json)

## 8. Streaming and finalization

**Hypothesis.** Smaller frames or less trailing silence would improve latency without losing fidelity. Nine matched cases at 20/40/80 ms all retained 45.59% WER at this size. Median first partial was 1,309/1,165/1,536 ms versus 1,064 ms for the documented 100 ms baseline. One 40 ms case had a provider error despite returning a final. Cutting artificial trailing silence from 1,200 ms to 320 ms increased WER to 48.53%, with first partial 1,444 ms and provider speech-end-to-final 85 ms. The baseline had a 99 ms speech-end-to-final median. Provider event intervals describe observed responses, not model inference or microphone-to-text latency. Mid-utterance shutdown still has a bounded failure path. Independent VAD pre-roll never enters the ASR audio feed; no second copy of the onset is sent. [Streaming trials and sample accounting](../evaluation/results/phase31/streaming.json)

## 9. Vocabulary biasing

**Hypothesis.** A small list recovers key entities without introducing unrelated station names. All conditions used identical 10 dB fan mixtures on 9 clips with and without expected entities, including Nizamabad and Shivaji Nagar confusables.

| Hints | WER | Entity precision | Recall | F1 | Unexpected IDs / clips |
| --- | ---: | ---: | ---: | ---: | ---: |
| None | 61.76% | — | 0% | 0% | 0/9 |
| Small, reference-derived oracle | 51.47% | 100% | 100% | 100% | 0/9 |
| Fixed two names | 60.29% | 60% | 50% | 54.55% | 2/9 |
| Fixed six names | 57.35% | 50% | 100% | 66.67% | 6/9 |
| Broad travel list | 64.71% | 44.44% | 66.67% | 53.33% | 5/9 |

Unexpected IDs count observed wrong canonical IDs, not the number of affected utterances. The oracle had access to the references; on OOV clips it received no hints. The fixed hints traded precision for recall. That does not support default global hints. No post-transcription substitutions were applied. [Keyterm measurements](../evaluation/results/phase31/keyterms.json)

## 10. Optional second pass

Sarvam REST from experiment 3 served as the prerecorded diagnostic. It replaced no live output and required no further calls. The three hardest clips selected by reference error and three seeded random clips each had unchanged subset WER under REST (77.27% and 22.73% respectively). Median additional REST round trip was 363 and 622 ms respectively. This gave no WER basis for a second pass. Confidence-based routing and a local Whisper model were deferred. [Paired second-pass diagnostic](../evaluation/results/phase31/summary.json)

## 11. Natural speech recording

The separate recorder contains 24 travel prompts, with 18 development and six held-out. Each partition includes English, Hindi and Hinglish. It requires explicit consent before enabling Record, offers playback and reference editing, and downloads audio and reference only on user action. Headless Chrome verified consent gating, synthetic capture, the review gate and discard without creating downloads. Real consented recordings and natural speech accuracy remain pending. [Recording instructions](../README.md#record-natural-speech)

## 12. Configuration decision and readiness

The serialized retry and endpointing follow-up produced **9/9 finals** in both AssemblyAI conditions with zero recorded provider errors. Successful cached original sessions were reused. Clean AssemblyAI WER was **48.53%**, against **45.59%** for Sarvam, with **16.67% vs 50.00%** entity recall and **20% vs 60%** numeric accuracy. Under 10 dB fan noise, AssemblyAI WER was **55.88%** versus **61.76%** for Sarvam, with **20% vs 40%** numeric accuracy and zero entity recall for both. The paired clean WER interval spans −8.33 to +16.42 percentage points for AssemblyAI minus Sarvam. The fan interval spans −18.57 to +6.56 points. Several earlier failures cleared when retried serially with explicit flush on shutdown. The experiment does not isolate service availability, concurrency and finalization changes from each other. AssemblyAI reached live partials in Chrome, but finalization or startup failed in the browser trials. It remains experimental. [Serial results](../evaluation/results/phase31/providers-serial.json) · [Browser failures](../evaluation/results/phase31/browser-assembly-failures.json)

The 48-case expansion selected the original Sarvam automatic code-mixed policy over native-script output. The original matched setting reproduced **38.21% WER**, **33.49% CER**, **62.07% entity recall** and **76% bounded numeric accuracy**. Native-script output reached **42.55% WER**, **36.43% CER**, **58.62% recall** and **80% numeric accuracy**, with one provider error and all 48 finals. Native-script first-partial and provider end-to-final medians were **1,129 / 193 ms**, versus **1,118 / 111 ms** for code-mixed. The paired normalized WER delta was +4.34 points, with a descriptive interval of −0.80 to +9.51 points. The numerical gain did not offset lower entity accuracy and slower finalization here. [Expanded matched results](../evaluation/results/phase31/expanded.json)

The recommendation is **Saaras v4 realtime, `auto`, `codemix`, `fast`, 100 ms PCM, necessary SoXR resampling, backend RNNoise off, and keyterms off**. Paid ASR still requires explicit opt-in at server launch. Keep browser processing configurable pending a physical capture-path comparison. In a repeat of the truncated English browser case, waiting for **Listening** restored the missing opening and matched the direct transcript. The ASR handshake was 104 ms versus 2,204 ms before and queue high water was one packet versus 22, so readiness and service startup time both changed. This verifies the operational mitigation for that clip and leaves the root cause of the initial omission open. [English readiness retry](../evaluation/results/phase31/browser-ready-en-01.json)

The final independent transport smoke decoded the return tone and accounted for 636 incoming frames and 101,760 samples at 16 kHz, with 9.99 ms median interarrival. It ran separately from the browser transcript probe because return-tone failures were observed in that probe. The ready-state English browser test accounted for 135,200 samples and had 1.07 ms live VAD P95. The Python test process peaked at 121.19 MiB, comparable to the 122.84 MiB Phase 3 browser run, with different synthetic stimuli and session duration. [Cloud transport regression](../evaluation/results/phase31/transport-regression.json)

Estimated incremental successful campaign usage was about **₹10.04** for Sarvam and **US$0.0164** for AssemblyAI, plus about **₹0.22** for the known successful Sarvam browser tests and **US$0.0025** for the initial AssemblyAI fixture smoke. Failed runs without billing acknowledgment are not priced in these estimates. Costs use the official pay-as-you-go rates and are not a statement of account charges. Full resource and latency details, including errors, script-aligned scores, substitutions, deletions and insertions, are available by configuration. [Comparison table](asr_comparison.md) · [Machine-readable summary](../evaluation/results/phase31/summary.json) · [Sarvam pricing](https://docs.sarvam.ai/api/getting-started/pricing) · [AssemblyAI pricing and session billing](https://www.assemblyai.com/products/streaming-speech-to-text)

**Phase 4 readiness.** The synthetic recognition quality targets were missed. High residual Hindi and Hinglish WER and frequent errors in station names or numbers remain the main blockers. The next evidence needed is a consented natural-speech development and held-out set, physical browser noise-suppression trials, and reliable alternative-provider live session finalization. No Phase 4 implementation was started.

## Phase 3.2 final independent validation

The configuration under test was fixed at **Sarvam Saaras v4 realtime, automatic language detection, codemix finals, fast partials, 100 ms PCM packets, 16 kHz mono via SoXR, backend RNNoise off, and keyterms off**. The frozen test set contains 60 public human recordings and 40 newly authored travel fixtures. Its license, provenance, selection, scoring and commands are documented separately. [Evaluation method](evaluation.md#phase-32-independent-asr-validation) · [Benchmark commands](../README.md#phase-32-independent-asr-validation)

### Browser and provider readiness

The browser distinguishes obtaining the microphone, connecting audio, connecting ASR and Listening. It shows **Listening** after LiveKit microphone publication and the first successful local PCM send to the connected provider. The backend keeps an ordered FIFO of at most 40 complete packets plus a partial packet, approximately four seconds at the default configuration. It sends the startup backlog at its original sample cadence so the provider does not receive a burst. The backend reports a provider startup timeout after 3.5 seconds per handshake. The UI also flags an audio path that stays unready for 12 seconds after microphone publication. Unit tests verify byte-exact startup delivery in order, pacing, a stalled handshake and no replay of confirmed packets after a reconnect.

Three isolated Chrome trials started the same earlier English fixture at transport connection, with a deliberate 1.2 s delay before the Sarvam handshake. The first trial with immediate backlog delivery reproduced missing opening words even though all 128,000 locally received PCM samples were sent. Both paced trials recovered “Book a train from” and returned identical final text. The station name remained imperfect. In the final repeat, detected speech started 1,195 ms before the provider was ready, the ASR queue peaked at 14 packets, and the browser displayed Listening about 2.0 s after transport Connected. The receipt, resampler and locally sent counts agreed on 151,840 samples. First partial from initial backend input was 3,594 ms and provider speech-end to final was 207 ms. This verifies the fix for that setup and shows the added delay from preserving the backlog at real-time cadence. [Unpaced control](../evaluation/results/phase32/readiness-cloud.json) · [Paced trial](../evaluation/results/phase32/readiness-paced-cloud.json) · [Paced repeat with state trace](../evaluation/results/phase32/readiness-paced-repeat.json)

This check used browser-generated PCM, LiveKit Cloud and live Sarvam. Playback of the return tone was disabled for this specific test. The backlog begins at the backend PCM boundary, so users should wait for Listening to avoid speaking before publication or subscription. Local sample accounting does not confirm exactly what the provider decoded or establish lossless end-to-end transport. Prior physical echo-only and double-talk validation remains pending, and no claim is made about the browser's AEC implementation or acoustic effectiveness.

### What explains the original high error rate

- **Scoring contributed to the headline error.** For the original 48 clips, normalization lowered WER from 43.63% to 38.21%, and script alignment lowered CER from 33.49% to 19.98%. The independent human Hindi cohort also showed a large CER difference, from 22.48% normalized to 12.79% script-aligned, while WER stayed near 20%. One human Hindi hypothesis used a Perso-Arabic script. The established alignment specifically transliterates Devanagari and does not account for all script differences.
- **The original eSpeak fixtures likely contributed.** The second TTS engine and new prompts produced 12.13% normalized WER, versus 38.21% on the original. That comparison changes the text, pronunciation and voice engine together. It cannot quantify the eSpeak contribution in isolation, and Sarvam generated the new fixtures.
- **Human code switching remained difficult.** The US English read speech scored 5.59% normalized WER, Hindi read speech 20.30%, and MUCS lecture Hinglish 48.02%. MUCS still scored 46.62% after script alignment. Several clips contain short technical fragments. For example, `human-hinglish-0145` had extensive edits involving canvas controls and scroll bars. Reference segmentation or recognition errors could each explain some differences. The holdout does not estimate live travel-conversation WER.
- **Fixed name aliases and number parsing inflated some critical misses.** The synthetic travel entity recall was 76.67% with strict aliases. Six missed names were identifiable variants and one was misspelled. Manual review found all 31 labeled numeric values in the final text, including six values the bounded parser missed. Live mixed-script names, unusual prices and dates can still need validation.
- **Transport startup accounted for a specific failure mode.** The original exact-input direct and application streams matched on 9/9 transcripts. The new Cloud trials reproduced opening-word omission with an unpaced queue and recovered it in two paced trials. Handshake durations varied, and those few trials do not establish a transport cause for the corpus WER.

For the prototype, use canonical station and airport IDs with mixed-script alias handling when entity resolution is added. Confirm ambiguous stations and airports, dates, times, fares and passenger counts before consequential actions. Low confidence in code-switched or fragmentary input should trigger a short clarification, especially when a critical value is missing or conflicting. [Independent results and limitations](evaluation.md#phase-32-independent-asr-validation)

### Final provider decision

Keep Sarvam as the prototype provider with the frozen configuration above. AssemblyAI returned all 20 finals in this serial benchmark, but it had higher matched human and synthetic WER and lower travel-name recall. Its shorter first-partial latency did not change the decision given the mismatched concurrency, output script differences and prior browser finalization failures. AssemblyAI remains experimental and Deepgram remains deferred. This closes the ASR phase with 43 Python and five JavaScript regression tests passing. [Matched results and regression details](evaluation.md#matched-assemblyai-check)
