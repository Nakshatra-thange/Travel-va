"""Build the vendored Indian airport snapshot from OurAirports (public domain).

Run occasionally; runtime never needs network. Output includes provenance.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
import urllib.request
from datetime import date
from pathlib import Path

SOURCE_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "travel_intelligence" / "data" / "indian_airports.json"

CITY_RENAMES = {
    "New Delhi": "delhi",
    "Delhi": "delhi",
    "Bombay": "mumbai",
    "Bangalore": "bengaluru",
    "Bengaluru": "bengaluru",
    "Calcutta": "kolkata",
    "Kolkata": "kolkata",
    "Madras": "chennai",
    "Chennai": "chennai",
    "Cochin": "kochi",
    "Kochi": "kochi",
    "Calicut": "kozhikode",
    "Ahmadabad": "ahmedabad",
    "Ahmedabad": "ahmedabad",
    "Allahabad": "prayagraj",
    "Poona": "pune",
    "Pune": "pune",
    "Bhopal": "bhopal",
}

ALIAS_RENAMES = {
    "iata:PNQ": {"Pune Airport", "Pune International Airport", "Lohegaon Airport", "पुणे एयरपोर्ट", "पुणे हवाई अड्डा"},
    "iata:BHO": {"Raja Bhoj Airport", "Raja Bhoj International Airport", "Bhopal Airport", "Bhopal International Airport", "राजा भोज हवाई अड्डा", "भोपाल एयरपोर्ट", "भोपाल हवाई अड्डा"},
    "iata:BOM": {"Mumbai Airport", "Bombay Airport", "Chhatrapati Shivaji Maharaj International Airport", "मुंबई एयरपोर्ट"},
    "iata:DEL": {"Delhi Airport", "Indira Gandhi International Airport", "दिल्ली एयरपोर्ट"},
    "iata:BLR": {"Bengaluru Airport", "Bangalore Airport", "Kempegowda International Airport", "बेंगलुरु एयरपोर्ट"},
}

NAME_RENAMES = {"iata:PNQ": "Pune Airport", "iata:BHO": "Raja Bhoj Airport"}


def slug(value: str) -> str:
    value = value.strip().casefold()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value or "unknown"


def city_id(municipality: str) -> str:
    name = municipality.strip()
    if name in CITY_RENAMES:
        return CITY_RENAMES[name]
    return slug(name)


def split_aliases(value: str) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def main() -> None:
    source = sys.argv[1] if len(sys.argv) > 1 else SOURCE_URL
    if source.startswith("http"):
        with urllib.request.urlopen(source, timeout=60) as response:
            text = response.read().decode("utf-8")
    else:
        text = Path(source).read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    chosen = [
        row for row in rows
        if row.get("iso_country") == "IN"
        and row.get("iata_code", "").strip()
        and row.get("type") in ("small_airport", "medium_airport", "large_airport")
    ]
    chosen.sort(key=lambda row: row["iata_code"])
    records = []
    for row in chosen:
        code = row["iata_code"].strip().upper()
        identifier = f"iata:{code}"
        name = NAME_RENAMES.get(identifier, row["name"].strip())
        municipality = row.get("municipality", "").strip()
        aliases = {row["name"].strip(), code, name}
        aliases.update(split_aliases(row.get("keywords", "")))
        if municipality:
            aliases.add(municipality)
            aliases.add(f"{municipality} Airport")
        aliases.update(ALIAS_RENAMES.get(identifier, set()))
        aliases.discard("")
        records.append({
            "id": identifier,
            "name": name,
            "kind": "airport",
            "city": city_id(municipality),
            "aliases": sorted(aliases - {name}, key=str.casefold),
            "source": f"{SOURCE_URL} (public domain; retrieved {date.today().isoformat()}; OurAirports id={row['id']}; ident={row['ident']}; IATA={code}; ICAO={row.get('icao_code','')}; GPS={row.get('gps_code','')})",
            "iata_code": code,
            "icao_code": row.get("icao_code", ""),
            "gps_code": row.get("gps_code", ""),
            "ident": row.get("ident", ""),
            "municipality": municipality,
            "scheduled_service": row.get("scheduled_service") == "yes",
            "wikipedia_link": row.get("wikipedia_link", ""),
        })
    payload = {
        "provenance": {
            "source": SOURCE_URL,
            "license": "Public domain; no permission required",
            "license_reference": "https://ourairports.com/about.html",
            "retrieved": date.today().isoformat(),
            "scope": "Indian airports with IATA codes; OurAirports small/medium/large airport records",
            "notes": "Generated snapshot. Curated aliases are merged at runtime. Railway stations and city identifiers are maintained separately.",
        },
        "records": records,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(records)} records to {OUT}")


if __name__ == "__main__":
    main()
