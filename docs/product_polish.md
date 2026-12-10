# Travel Voice product polish

The redesigned interface keeps the microphone, journey and conversation in view. The composer accepts the same requests by voice or text. Previous searches collapse under a single heading. Settings opens the existing microphone controls and engineering diagnostics.

## Travel behaviour

- Pune Railway Station, Pune Station, Pune Jn and Hindi variants resolve to Pune Junction. The registry keeps its compatibility identifier and sends `PUNE` to RailRadar. RailRadar's authenticated station search confirmed `PUNE`, `BPL`, `MMCT`, `CSMT`, `RKMP` and `NDLS`. It also returned both Dadar codes. The registry distinguishes Dadar Central and Dadar Western and asks for clarification on “Dadar”. [Indian Railways station list](https://railsahyog.in/show-stations.aspx?alpha=D&opt=stb&state=Maharashtra) · [RailRadar Pune Junction](https://railradar.in/station/pune)
- Switching between flights and trains preserves the cities, travel date, passenger count and applicable budget. It clears the previous mode's cabin, departure-time and service preferences. The Pune-to-Bhopal regression checks both directions and the choice between Bhopal Junction and Rani Kamlapati.
- The authenticated dated Pune–Bhopal lookup on 10 December 2026 returned four schedules for the following day. The AC 3 Tier lookup returned two services whose timetables listed 3A. The filter checks route results and consults up to three service timetables if class metadata is missing. Coverage was partial. The class listing supplies no seat availability, RAC, waitlist or fare evidence. [RailRadar train details](https://railradar.in/docs/get-train-details)
- Live cards distinguish published schedules from tracking. Unavailable data stays absent or is marked unverified. Demo cards and spoken quotes explicitly disclose simulation. Spoken search summaries omit itinerary detail shown on the cards.

## Browser screenshots

Captured and inspected in Chrome at 1440 × 1000 and 390 × 844. Both versions received the same controlled itinerary fixtures through a loopback test server. The fixtures illustrate presentation and do not represent verified offers.

| View | Checkpoint 551d923 | Redesigned |
| --- | --- | --- |
| Desktop rail | [Before](screenshots/product-before-desktop.png) | [After](screenshots/product-after-desktop.png) |
| Mobile rail | [Before](screenshots/product-before-mobile.png) | [After](screenshots/product-after-mobile.png) |
| Desktop flight | | [After](screenshots/product-after-desktop-flight.png) |
| Mobile demo | | [After](screenshots/product-after-mobile-demo.png) |

Chrome verified the responsive width, journey summary, collapsed search history, overnight labels, missing live fares, demo currency formatting, typed Enter submission, mute and unmute, disconnect, and Settings disclosure.

## Verification results

| Check | Result |
| --- | --- |
| Python suite | 116 passed |
| JavaScript suite | 7 passed |
| Hosted end-to-end voice smoke | 1 of 2 passed |
| Physical microphone and speakers | Pending |

Both hosted attempts used the same synthetic Chrome microphone fixture and decoded response audio. The first Sarvam transcript repeated “friends” and produced no matching search. The second recognized Mumbai Central to New Delhi Railway Station, committed once, rendered one RailRadar schedule with the unavailable fare label, and completed playback. This check makes no claim about physical microphone accuracy or live Aviationstack coverage.

```sh
.venv/bin/python -m unittest discover -s tests
node --test
.venv/bin/python -m evaluation.real_travel_smoke --output /tmp/travel-voice-cloud.json
.venv/bin/python -m transport.server --voice-agent --travel-provider live
```

For a local interaction check, connect and wait for **Listening**. Type or say “Find flights from Pune to Bhopal tomorrow for two travellers”, followed by “Can you also check trains?” Choose “Bhopal Junction”, then ask for “AC 3 Tier”. The journey retains Pune, Bhopal, the date and two travellers. Availability depends on provider coverage. Launch with `--travel-provider mock` to try the same flow with reproducible simulated offers.

## Natural dates and dialogue fixes

The missing date formats and the repeated Bhopal clarification were reproducible with typed input. The date parser now handles day-first and month-first wording, English ordinals, Hindi and Romanized number words, and relative dates in Asia/Kolkata. It uses day/month order for Indian numeric dates, requires four digits for an explicit year, and asks for clarification on invalid, past, competing or under-specified dates. A standalone date answers the pending question. Corrections preserve a confirmed station or airport when the user repeats its city in the same mode. The results view uses the active search generation, so an acknowledgement leaves the latest search open.

RailRadar returned both Goa Express numbers for Pune to Bhopal on 15 December 2026. The two rows showed 04:30 to 19:10 IST on service day two, and both provider timetables listed Vasco da Gama to Hazrat Nizamuddin. Indian Railways published the change from 12779 to 17379 effective 1 January 2027. The adapter collapses the two rows only when they agree on route, scheduled times and service day. It uses the service's origin date for the cutover, retains the alternate identifier in diagnostics and preserves separate rows when the timestamps disagree. [Northern Railway notice](https://nr.indianrailways.gov.in/documents/press-release/preview/1523) · [South Western Railway notice](https://swr.indianrailways.gov.in/documents/press-release/preview/1398)

- Local regressions passed 123 Python and 8 JavaScript tests. Date cases use a frozen 10 December 2026 reference and cover IST rollover, month and year boundaries, and leap years. Chrome verified that “Thank you” preserves the active cards and that a subsequent date change moves them into collapsed history.
- A focused LiveKit Cloud test used a typed Pune–Bhopal request for two and a synthetic spoken date. Sarvam returned “On 15th of December.” The app resolved 15 December 2026, retained the two passengers and route, and Chrome decoded both spoken replies. The travel results used explicit mock inventory.
- The existing synthetic correction smoke committed two turns. It misrecognized the first route, and the second response timed out before Chrome decoded it. The tests used synthetic audio. Physical microphone and speaker behavior was outside this verification.
