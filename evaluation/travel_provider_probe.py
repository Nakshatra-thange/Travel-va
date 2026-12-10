"""Explicit, bounded authenticated capability probe. No raw responses or credentials."""
import argparse
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re

from aiohttp import ClientSession, ClientTimeout
from dotenv import dotenv_values

from transport.config import ROOT
from travel_intelligence.parsing import IST


async def probe():
    config = {**dotenv_values(ROOT / ".env"), **os.environ}
    air, rail = config["AVIATIONSTACK_API_KEY"], config["RAIL_RADAR_API_KEY"]
    today = datetime.now(IST).date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    reservation = dict(source="MMCT", destination="NDLS", journeyDate=tomorrow, classCode="3A", quotaCode="GN")
    airports = {f"airport_{code}": ("air", "airports", dict(iata_code=code, limit=1))
                for code in ("PNQ", "BHO", "BOM", "DEL", "IDR")}
    requests = airports | {
        "airline": ("air", "airlines", dict(iata_code="AI", limit=1)),
        "live_flights": ("air", "flights", dict(dep_iata="BOM", arr_iata="DEL", limit=2, offset=0)),
        "flight_date": ("air", "flights", dict(flight_date=today.isoformat(), dep_iata="BOM", arr_iata="DEL", limit=1)),
        "future": ("air", "flightsFuture", dict(iataCode="BOM", type="departure", date=tomorrow)),
        "station": ("rail", "lookup/search/stations", dict(q="Bhopal", limit=3)),
        "between": ("rail", "trains/between/MMCT/NDLS", dict(date=tomorrow)),
        "schedule": ("rail", "trains/12951", {}),
        "running": ("rail", "trains/12951/live", {}),
        "fare": ("rail", "trains/12951/fare", reservation),
        "seats": ("rail", "trains/12951/seats", reservation),
    }
    out = {}
    limited = set()
    async with ClientSession(timeout=ClientTimeout(total=8), trust_env=False) as session:
        for label, (provider, endpoint, params) in requests.items():
            if provider in limited:
                out[label] = {"status": "skipped_after_quota_or_rate_limit"}
                continue
            params = params | ({"access_key": air} if provider == "air" else {})
            headers = {"X-Api-Key": rail} if provider == "rail" else {}
            host = "api.aviationstack.com" if provider == "air" else "api.railradar.in"
            try:
                async with session.get(f"https://{host}/v1/{endpoint}", params=params,
                                       headers=headers, allow_redirects=False) as response:
                    data = await response.json(content_type=None)
                    error = data.get("error") or {}
                    code = str(error.get("code", "")) if isinstance(error, dict) else ""
                    raw = data.get("data")
                    first = raw[0] if isinstance(raw, list) and raw else raw if isinstance(raw, dict) else {}
                    first = first if isinstance(first, dict) else {}
                    report = dict(http=response.status, code=code if re.fullmatch(r"[a-zA-Z0-9_]{1,55}", code) else None,
                                  fields=sorted(first), count=len(raw) if isinstance(raw, list) else first.get("count"),
                                  pagination={key: value for key, value in (data.get("pagination") or {}).items() if type(value) is int},
                                  limits={key: int(value) for key, value in response.headers.items()
                                          if key.casefold().startswith("x-ratelimit-") and value.isdigit()})
                    if provider == "air":
                        report.update(iata=first.get("iata_code"),
                                      route=[(first.get(side) or {}).get("iata") for side in ("departure", "arrival")],
                                      flight_fields={side: sorted(first.get(side) or {}) for side in ("departure", "arrival", "flight")},
                                      actual_present={side: bool((first.get(side) or {}).get("actual")) for side in ("departure", "arrival")})
                    elif label == "between" and first.get("trains"):
                        report["row_fields"] = sorted(first["trains"][0])
                    elif label == "station":
                        report["station_codes"] = [r.get("code") for r in (raw if isinstance(raw,list) else first.get("stations",first.get("results",[]))) if isinstance(r,dict)]
                    out[label] = report
                    if response.status == 429 and (next((n for k,n in report["limits"].items() if k.casefold()=="x-ratelimit-remaining-month"), None) == 0
                                                    or provider == "air"):
                        limited.add(provider)
            except Exception as exc:
                out[label] = {"failure": type(exc).__name__}
    out["pnr"] = {"status": "not_probed_without_consented_valid_pnr"}
    return out


async def normalized(only=None):
    from travel_intelligence.providers import LiveProviders
    from travel_intelligence.registry import Registry
    from travel_intelligence.tools import Dispatcher, Request

    config = {**dotenv_values(ROOT / ".env"), **os.environ}
    registry = Registry()
    backend = LiveProviders(registry, config["AVIATIONSTACK_API_KEY"], config["RAIL_RADAR_API_KEY"])
    dispatcher = Dispatcher(backend, timeout=12)
    now = datetime.now(IST)
    cases = (
        ("tracking", "search_flights", "iata:BOM", "iata:DEL", now.date()),
        ("future_schedule", "search_flights", "iata:BOM", "iata:DEL", now.date()+timedelta(days=1)),
        ("rail_schedule", "search_trains", "rail:MMCT", "rail:NDLS", now.date()+timedelta(days=1)),
    )
    try:
        rows = {}
        for label, tool, origin, destination, day in cases:
            if only and label != only:
                continue
            request = Request(tool=tool, origin=origin, destination=destination, travel_date=day)
            result = await dispatcher.run(request, now, lambda: True)
            rows[label] = {"error": result.error, "source": result.source.model_dump(mode="json"),
                           "cards": len(result.cards), "simulated": result.simulated,
                           "matches_route": all(card.origin == origin and card.destination == destination for card in result.cards),
                           "all_fares_missing": all(card.total_fare_paise is None for card in result.cards),
                           "actual_departures": sum(card.actual_departure is not None for card in result.cards),
                           "actual_arrivals": sum(card.actual_arrival is not None for card in result.cards)}
        return rows
    finally:
        await backend.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("tracking", "future_schedule", "rail_schedule"))
    parser.add_argument("--normalized", action="store_true", help="Run three route requests through the normal adapters")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(normalized(args.case) if args.normalized else probe()), indent=2)+"\n")
