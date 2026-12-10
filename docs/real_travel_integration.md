# Real travel integration

Live mode uses Aviationstack for flight tracking and scheduled flight information, and RailRadar for train schedules and reported running status. Mock mode remains explicit and reproducible. There is no booking integration.

## Authenticated capability matrix

| Aviationstack request | Observation | Application policy |
| --- | --- | --- |
| HTTPS /flights, BOM → DEL, two rows | 200, matching origin and destination, pagination total 341 in that probe | Treat as tracking information. Filter returned rows by requested route and date. |
| /flights response | Scheduled and actual keys, flight status, flight number and airline data. Actual timestamps were null in the first capability sample. Normalized tracking included four actual departures. | Display actual times where present, identified separately from scheduled times. |
| /flights date filter | 403 function access restricted | Filter the returned records locally and report limited coverage. No historical endpoint claim. |
| /flightsFuture, BOM departures on next date | 200, 100 rows in the first page and 669 total reported | The endpoint supplies schedule records. The initial route-normalization smoke was rate-limited. An isolated one-page recheck returned 12 matching future-schedule cards with partial coverage. |
| /airports, PNQ/BHO/BOM/DEL/IDR | 403 function access restricted for all five | Retain the existing sourced local registry. |
| /airlines | 403 function access restricted | Use names only when a flight payload contains one. |
| Fare, seats, booking | No supported capability established | Report fares unavailable. Do not offer ticket inventory or booking. |
| Rate limit and monthly allowance | Later adapter probe returned HTTP 429. No account-specific limit headers were reported. | Do not retry 429 immediately. Published entry plan lists 100 requests monthly, which does not establish this account's active quota. |

APILayer’s official documentation and field guides supplemented the authenticated probes. The requested Aviationstack URL itself did not load in the browsing tool. The future endpoint accepting a date does not establish reservation inventory. [Official Aviationstack API reference](https://apilayer.portal.swaggerhub.com/aviationstack/docs/api-documentation) · [Aviationstack FAQ](https://aviationstack.com/faq) · [Developer field examples](https://aviationstack.com/devtools/) · [Published plans](https://aviationstack.com//pricing)

| RailRadar request | Observation | Application policy |
| --- | --- | --- |
| /lookup/search/stations, Bhopal | 200, BPL and BPKA returned | Lookup verified. Older canonical station data remains in the registry. Provider directory responses are not persisted. |
| /trains/between/MMCT/NDLS with journey date | 200, one dated service | Use timetable segments and day offsets. |
| /trains/12951 | 200, train and route data | Schedule and train identity verified. |
| /trains/12951/live | 200, running status, tracking mode, delay and update fields | Running status requires validated train identity and update time. |
| /trains/12951/fare and /seats | 403 plan upgrade required | Report fares and availability unavailable. A requested class is unverified against the train. |
| /pnr/{pnr} | Documented; no valid consented PNR was supplied to probe | The live mode reports unavailable. |
| Account quota headers | 500 per month and 30 per minute reported | Provider limits are enforced by the upstream service. |

RailRadar documents the reservation feeds as third-party aggregates. Quota headers are account-specific observations. [RailRadar API](https://railradar.in/docs) · [Dated route schema](https://railradar.in/docs/trains-between-stations) · [Quota headers](https://railradar.in/docs/rate-limits)

[Sanitized authenticated results](../evaluation/results/real-travel-capabilities.json) · [Normalized adapter smoke](../evaluation/results/real-travel-normalized.json) · [Isolated future-route recheck](../evaluation/results/real-travel-future-check.json)

## Provider and dialogue behavior

The server owns one reusable asynchronous HTTPS session. Validated committed requests reach a provider adapter through the existing dispatcher. Network work has bounded timeouts and one transient retry. Tracking may scan a second page when the first page supplies few matching destinations. Future schedules use one page to conserve quota. If a second page cannot be fetched, any valid first-page records stay labeled as partial coverage. Key, subscription, quota, rate, malformed and network failures remain distinguishable. No provider response is persisted or cached for reuse across searches while retention terms remain unverified. Live-mode errors never trigger mock inventory.

Aviationstack tracking preserves provider timestamps. Future schedules support dated timestamps and local clock values. Returned weekday and dated departure must agree with the requested date when supplied. A clock-only arrival carries no asserted date. No duration is inferred from an undated arrival. RailRadar departure and arrival use the documented route-day difference. Both provider adapters validate canonical route identifiers before surfacing rows. No logos, unsourced stops, price estimates, or booking actions are displayed.

Mumbai airport aliases include Bombay Airport, Mumbai Airport, BOM and both shortened official-name variants. Known Mumbai in air mode resolves to the single airport associated with the city in the current registry. More than one matching airport still requires clarification. Pending candidates record the slot, IDs, names and generation. “Yes, that only” confirms a single candidate. Ambiguous confirmation leaves the tool undispatched.

Budget parsing stores paise and distinguishes per-passenger from total budgets. A scoped budget persists through party-size or route corrections. Mock totals are compared on the proper basis. Live mode keeps the budget but cannot determine affordability with these subscriptions. Fare negotiation and confirmed class or seat filtering need a verified fare and reservation feed. Unrelated words such as “They are here” leave the journey intact and do not dispatch another tool.

The concise speech path uses deterministic display and speech representations. Live cards and historical cards are separate by generation. Cards expand for details and show source and retrieval time. The journey summary displays confirmed route, date, mode, passengers, budget and preference. Use the typed field or microphone to make corrections.

The local voice logs contained one eSpeak fallback with `tts_invalid_stream`. This code classifies an invalid or failed primary stream and does not isolate its lower-level cause. eSpeak now needs explicit opt-in. A transient hosted failure before audio can retry once. An error after audio preserves the visible response and shows a voice-unavailable indicator.

## Conversation replay and smoke

| Typed check | Before | After |
| --- | --- | --- |
| Pune → Bhopal, then “Bhopal Airport” | Resolved after the microphone reliability work | Preserved |
| “Actually, make it three passengers” | Updated passengers | Preserved route and date |
| “They are here” | Intent clarification | Active journey retained without dispatch |
| Evening and ₹3,000 per passenger | Budget wording triggered intent clarification | Evening and three passengers preserved, budget stored per passenger |
| New Pune → Bhopal; Hinglish Pune → Indore | Prior same-mode preferences could carry into new routes | Fresh route uses fresh preferences |
| Change destination to Delhi then Mumbai | Mumbai triggered clarification | Corrected route resolves to BOM |
| Single candidate plus “Yes, that only” | Repeated destination clarification | Confirmation selects BOM |
| Full Mumbai airport name | Existing full canonical name resolved | Shortened and full matching aliases now resolve |

A generated-speech Chrome and LiveKit run used one authenticated RailRadar route. It committed once, showed one verified timetable card, labeled fare unavailable and decoded the concise hosted reply. The authenticated adapter smoke separately showed 12 tracking cards and one train schedule card. The isolated future-route recheck returned 12 matching schedule cards. No physical microphone acceptance was performed for this change. [Typed transcript replay](../evaluation/results/real-travel-typed.json) · [Synthetic voice smoke](../evaluation/results/real-travel-voice.json)

## Commands

```sh
.venv/bin/python -m transport.server --voice-agent --travel-provider live
.venv/bin/python -m transport.server --voice-agent --travel-provider mock
.venv/bin/python -m transport.server --replay
.venv/bin/python -m evaluation.travel_provider_probe --output /tmp/travel-capabilities.json
.venv/bin/python -m evaluation.travel_provider_probe --normalized --output /tmp/travel-normalized.json
.venv/bin/python -m evaluation.travel_provider_probe --normalized --case future_schedule --output /tmp/travel-future.json
.venv/bin/python -m evaluation.travel_usability_replay --output /tmp/travel-typed.json
.venv/bin/python -m evaluation.real_travel_smoke --output /tmp/travel-voice.json
.venv/bin/python -m unittest discover -s tests
node --test
```

The authenticated commands can consume quota. The routine regression suite mocks provider calls. Stop the first server before starting another on the same port. Open the [live interface](http://127.0.0.1:8080/) or [evaluation dashboard](http://127.0.0.1:8080/evaluation).
