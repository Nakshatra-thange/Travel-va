# Guwahati dialogue and provider incident

## Confirmed root cause

The exact typed replay reproduced all five reported turns against checkpoint `1dbeb5f`, with the Aviationstack rate-limit result injected. Slot extraction captured Delhi and Guwahati on turns one and three. Delhi Airport and Guwahati Airport were confirmed on the flight search, and the December 18 date survived the provider failure and the transport change. The switch cleared the incompatible airport identifiers and retained Guwahati as provisional rail evidence. The registry had zero Guwahati rail candidates. The reducer recorded “Which station in Guwahati?” but the spoken renderer used the generic destination prompt when there were no candidates. “Yes” changed the origin only. The typed trace contains no model proposal on these turns.

The registry now includes the airport operator's GAU identifier and Indian Railways' GHY and KYQ codes, with Hindi and Romanized aliases. Confirmed city IDs are persisted independently of airport and station choices. A city with an unresolved station stays in the journey and a pending station question names the city. [Airport operator](https://lgbia-guwahati.adaniairports.com/en/about-us) · [Indian Railways stations](https://indianrailways.gov.in/station_name.pdf#page=114)

| Turn | Before | After |
| --- | --- | --- |
| Flight request | Delhi Airport and Guwahati Airport confirmed. Asked date. | Same cities and airports. Asked date. |
| “On 18th of December” | Dispatched DEL–GAU for December 18. Returned generic busy reply. | Same request and retained state. Explicit rate-limit reply. |
| Train request | Cleared the airport IDs and retained Guwahati text. Asked which Delhi station. | Retained both canonical cities and date. Asked which Delhi station. |
| “Dalli Junction” | Offered Delhi Junction. | Offered Delhi Junction. |
| “Yes” | Confirmed Delhi Junction. Said “Where would you like to go?” | Confirmed only Delhi Junction. Asked for Guwahati railway station or Kamakhya Junction. |
| “Guwahati railway station” | Continued the generic destination clarification. | Dispatched DLI–GHY for December 18. |

[Before trace](../evaluation/results/guwahati/typed-before.json) · [After trace](../evaluation/results/guwahati/typed-after.json)

## Aviationstack

A current replay of `GET /v1/flightsFuture` with `iataCode=DEL`, `type=departure`, `date=2026-12-18`, and `limit=100` returned HTTP **429**, `rate_limit_reached`, and `Retry-After: 60`. The sanitized message said the subscription's rate limit was exceeded. No flight data or monthly quota header was returned. Two authenticated attempts were made. The first response's error field had a string shape that the diagnostic did not capture fully. The second supplied the recorded status and structured body. The historical response was unavailable, so the fresh response verifies a reproducible rate limit. The app filters for GAU after the upstream departure request succeeds. Response classification retains distinct outcomes for quota, credentials, restrictions, invalid parameters, timeouts and empty results. [Connected diagnostics](../evaluation/results/guwahati/connected.json) · [Aviationstack error definitions](https://apilayer.portal.swaggerhub.com/aviationstack/docs/getting-started)

## Interpreter and voice verification

Seven deterministic typed turns bypassed OpenRouter, including the five reported turns. The single hosted control “Let's leave out of Mumbai” completed in 1.96 seconds. Its schema validated, its cited origin change was applied, and GAU and December 18 were preserved. The observed control had no authentication error, timeout or fallback. This does not measure the overall fallback rate.

The full synthetic Chrome/LiveKit/Sarvam voice replay did not reproduce correctly transcribed inputs. It recognized Delhi–Guwahati as Bali–Doha, returned an incomplete train request, decoded three replies, then timed out on the fourth response before injection of “Yes.” The original physical microphone session had no saved local trace. [Synthetic replay](../evaluation/results/guwahati/synthetic-voice.json)

A hybrid run submitted three exact typed turns and decoded three replies, then timed out during setup. An isolated spoken confirmation with the pre-confirmation state seeded exposed another defect. Sarvam transcribed “Yes, that one” as “Yes, not one,” and the reducer moved an unresolved origin issue behind the destination issue. The fix retains the current unresolved slot and treats mixed affirmative and negative wording as a request to reconfirm. On the final seeded run, Sarvam transcribed “Yes, correct.” The app confirmed DLI, kept Guwahati and December 18, asked which Guwahati station, and returned a reply Chrome decoded. It did not dispatch while the station was unresolved. [Hybrid attempt](../evaluation/results/guwahati/hybrid-attempt.json) · [Mixed confirmation before the ordering fix](../evaluation/results/guwahati/spoken-mixed-before.json) · [Final isolated spoken confirmation](../evaluation/results/guwahati/spoken-confirmation.json)

All 132 Python and 8 JavaScript tests passed. The unchanged contextual benchmark passed all 115 frozen transitions. Physical microphone verification remains open.

Existing opt-in debug recording now emits the raw transcript, extraction, proposed and validated updates, complete state before and after merge, candidate and clarification evidence, dispatch arguments, and sanitized provider HTTP details. The interpreter trace explains whether it was needed, bypassed, applied or rejected. Raw traces are emitted only to the consented local recorder. [Local recording procedure](real_microphone_debugging.md)

```sh
.venv/bin/python -m evaluation.guwahati_dialogue --output /tmp/guwahati-replay.json
.venv/bin/python -m unittest discover -s tests
node --test
```
