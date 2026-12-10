"""Curated local Indian travel directory, independent of the frozen ASR lexicon."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata

from rapidfuzz import fuzz, process

from perception.travel import TERMS

RAIL = "https://indianrailways.gov.in/station_name.pdf"
AIR = "https://www.airindiaexpress.com/en-in/book-flights/domestic-flights"
MINISTRY = "https://www.civilaviation.gov.in/sites/default/files/2025-03/Annual%20Report%20Civil%20Aviation%20for%20the%20year%202024-25%20English_0.pdf"
OURAIRPORTS = "https://ourairports.com/about.html (public domain); https://davidmegginson.github.io/ourairports-data/airports.csv"
GUWAHATI_AIR = "https://lgbia-guwahati.adaniairports.com/en/about-us"
BHOPAL_RAIL = "https://indianrailways.gov.in/Railway_station_zone-category_wise_list.pdf"
DATA = Path(__file__).resolve().parent / "data"

CITIES = (
    ("mumbai", "Mumbai", "Bombay|मुंबई"),
    ("delhi", "Delhi", "Dilli|New Delhi|दिल्ली|नई दिल्ली"),
    ("bengaluru", "Bengaluru", "Bangalore|बैंगलोर|बेंगलुरु"),
    ("pune", "Pune", "Poona|पुणे|पुना"),
    ("guwahati", "Guwahati", "Gauhati|Guvahati|Guwahathi|Guwahatee|गुवाहाटी|गौहाटी|गुवाहटी"),
    ("bhopal", "Bhopal", "Bhojpal|Bhoopal|Bhupal|भोपाल|भोजपाल|भूपाल|भोपाल"),
    ("ahmedabad", "Ahmedabad", "Ahmadabad|अहमदाबाद"),
    ("chennai", "Chennai", "Madras|चेन्नई"),
    ("hyderabad", "Hyderabad", "हैदराबाद"),
    ("kolkata", "Kolkata", "Calcutta|कोलकाता"),
    ("kochi", "Kochi", "Cochin|कोच्चि"),
    ("jaipur", "Jaipur", "जयपुर"),
)
RAILS = (
    ("CSMT", "Chhatrapati Shivaji Maharaj Terminus", "mumbai", "CSTM|Mumbai CST|Mumbai CSMT|Victoria Terminus|VT|Chhatrapati Shivaji Terminus|छत्रपति शिवाजी महाराज टर्मिनस|छत्रपति शिवाजी महाराज Terminus"),
    ("MMCT", "Mumbai Central", "mumbai", "Bombay Central|Mumbai Central Railway Station|Mumbai Central Station|BCT|मुंबई सेंट्रल"),
    ("LTT", "Lokmanya Tilak Terminus", "mumbai", "Lokmanya Tilak|लोकमान्य तिलक टर्मिनस"),
    ("BDTS", "Bandra Terminus", "mumbai", "Bandra Terminal|बांद्रा टर्मिनस"),
    ("DR", "Dadar Central", "mumbai", "Dadar|Dadar station|Dadar Central Railway Station|दादर|दादर सेंट्रल"),
    ("DDR", "Dadar Western", "mumbai", "Dadar|Dadar station|Dadar West|Dadar Western Railway Station|दादर|दादर पश्चिम"),
    ("NDLS", "New Delhi Railway Station", "delhi", "New Delhi station|नई दिल्ली रेलवे स्टेशन"),
    ("NZM", "Hazrat Nizamuddin", "delhi", "Hazrat Nizamuddin station|निजामुद्दीन"),
    ("DLI", "Delhi Junction", "delhi", "Old Delhi station|पुरानी दिल्ली"),
    ("SBC", "KSR Bengaluru", "bengaluru", "Bengaluru City Junction|Bangalore City Junction|KSR Bangalore"),
    ("YPR", "Yesvantpur Junction", "bengaluru", "Yeshwantpur Junction|Yesvantpur|यशवंतपुर"),
    ("PA", "Pune Junction", "pune", "Pune station|Pune Railway Station|Pune Jn|Pune Jn.|Poona Junction|Poona Railway Station|Puna Junction|Pune relve station|पुणे जंक्शन|पुणे रेलवे स्टेशन|पुणे रेल्वे स्टेशन|Pune Railway Stn|Pune rail station"),
    ("BPL", "Bhopal Junction", "bhopal", "Bhopal Jn|Bhopal Junction railway station|Bhopal station|Bhopal Railway Station|भोपाल जंक्शन|भोपाल जंक्शन रेलवे स्टेशन"),
    ("RKMP", "Rani Kamlapati railway station", "bhopal", "Rani Kamalapati railway station|Rani Kamlapati Railway Station|Rani Kamalapati Railway Station|Rani Kamlapati station|Rani Kamalapati station|Rani Kamlapati|Rani Kamalapati|Rani Kamlapati Bhopal|Rani Kamalapati Bhopal|रानी कमलापति रेलवे स्टेशन|रानी कमलापती रेलवे स्टेशन|रानी कमलापति रेलवे स्टेशन|Habibganj|Habibganj railway station|Habibganj Junction|HBJ"),
    ("ADI", "Ahmedabad Junction", "ahmedabad", "Kalupur station|Ahmedabad station|अहमदाबाद जंक्शन|अहमदाबाद Junction"),
    ("MAS", "MGR Chennai Central", "chennai", "Chennai Central|Madras Central|चेन्नई सेंट्रल"),
    ("SC", "Secunderabad Junction", "hyderabad", "Secunderabad|सिकंदराबाद जंक्शन"),
    ("HWH", "Howrah Junction", "kolkata", "Howrah|हावड़ा जंक्शन"),
    ("ERS", "Ernakulam Junction", "kochi", "Ernakulam South|एर्नाकुलम जंक्शन"),
    ("GHY", "Guwahati railway station", "guwahati", "Guwahati Junction|Guwahati Station|Gauhati Railway Station|Gauhati Junction|गुवाहाटी रेलवे स्टेशन|गुवाहाटी जंक्शन"),
    ("KYQ", "Kamakhya Junction", "guwahati", "Kamakhya|Kamakhya Railway Station|Kamakhya Jn|Kamakhia Junction|कामाख्या|कामाख्या जंक्शन"),
    ("JP", "Jaipur Junction", "jaipur", "Jaipur station|जयपुर जंक्शन"),
)
AIRPORTS = (
    ("BOM", "Chhatrapati Shivaji Maharaj International Airport", "mumbai", "Mumbai Airport|Bombay Airport|Chhatrapati Shivaji Airport|Chhatrapati Shivaji Maharaj Airport|Mumbai International Airport|छत्रपति शिवाजी महाराज एयरपोर्ट|मुंबई एयरपोर्ट"),
    ("DEL", "Indira Gandhi International Airport", "delhi", "IGI|Delhi airport|दिल्ली एयरपोर्ट"),
    ("BLR", "Kempegowda International Airport", "bengaluru", "Bangalore airport|Bangalore international airport|बेंगलुरु एयरपोर्ट"),
    ("PNQ", "Pune Airport", "pune", "Lohegaon Airport|पुणे एयरपोर्ट"),
    ("AMD", "Sardar Vallabhbhai Patel International Airport", "ahmedabad", "Ahmedabad Airport|अहमदाबाद एयरपोर्ट"),
    ("MAA", "Chennai International Airport", "chennai", "Chennai Airport|Madras Airport"),
    ("HYD", "Rajiv Gandhi International Airport", "hyderabad", "Hyderabad Airport|Shamshabad Airport"),
    ("CCU", "Netaji Subhas Chandra Bose International Airport", "kolkata", "Kolkata Airport|Calcutta Airport"),
    ("COK", "Cochin International Airport", "kochi", "Kochi Airport|Cochin Airport"),
    ("GAU", "Lokapriya Gopinath Bordoloi International Airport", "guwahati", "Guwahati Airport|Gauhati Airport|Borjhar Airport|LGBI Airport|गुवाहाटी हवाई अड्डा|गुवाहाटी एयरपोर्ट"),
    ("JAI", "Jaipur International Airport", "jaipur", "Jaipur Airport|Sanganer Airport"),
)


def normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("़", "")
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else " " for c in value).split())


@dataclass(frozen=True, slots=True)
class Entity:
    id: str
    name: str
    kind: str
    city: str
    aliases: tuple[str, ...]
    source: str


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    name: str
    kind: str
    alias: str
    lexical: float
    phonetic: float | None
    context: float
    score: float
    evidence: str


@dataclass(frozen=True, slots=True)
class Resolution:
    selected: str | None
    candidates: tuple[Candidate, ...]
    reason: str


def catalog():
    prior = {row.id: row for row in TERMS}
    entities = {}

    def add(entity):
        previous = entities.get(entity.id)
        if previous is None:
            entities[entity.id] = entity
            return
        aliases = tuple(dict.fromkeys((*previous.aliases, *entity.aliases, entity.name)))
        source = previous.source
        if entity.source and entity.source not in source:
            source = f"{source}; {entity.source}"
        entities[entity.id] = Entity(previous.id, previous.name, previous.kind, previous.city, aliases, source)

    for code, name, aliases in CITIES:
        add(Entity(f"city:{code}", name, "city", code, tuple(aliases.split("|")), MINISTRY))
    for prefix, kind, rows, source in (("rail", "station", RAILS, RAIL), ("iata", "airport", AIRPORTS, AIR)):
        for code, name, city, aliases in rows:
            identifier = f"{prefix}:{code}"
            previous = prior.get(identifier)
            editorial = tuple(aliases.split("|")) + (previous.aliases if previous else ())
            add(Entity(identifier, name, kind, city, tuple(dict.fromkeys((code, *editorial))),
                       BHOPAL_RAIL if city == "bhopal" and kind == "station" else GUWAHATI_AIR if code == "GAU" else source))

    snapshot = DATA / "indian_airports.json"
    if snapshot.exists():
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
        records = payload.get("records", payload if isinstance(payload, list) else [])
        generated_cities = {}
        for row in records:
            city = row.get("city") or "unknown"
            generated_cities.setdefault(city, row.get("municipality") or city.replace("-", " ").title())
        for city, name in generated_cities.items():
            if f"city:{city}" not in entities:
                add(Entity(f"city:{city}", name, "city", city, (name,), OURAIRPORTS))
        for row in records:
            city = row.get("city") or "unknown"
            add(Entity(row["id"], row["name"], "airport", city,
                       tuple(row.get("aliases", ())), row.get("source", OURAIRPORTS)))
    return tuple(entities.values())


@lru_cache(maxsize=2048)
def ipa(text):
    executable = shutil.which("espeak-ng")
    if not executable:
        return None
    language = "hi" if re.search(r"[\u0900-\u097f]", text) else "en-in"
    try:
        result = subprocess.run([executable, "-q", "--ipa", "-v", language, "--stdin"],
                                input=text, text=True, capture_output=True, timeout=1, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return "".join(c for c in unicodedata.normalize("NFD", result.stdout) if unicodedata.category(c).startswith("L")) or None


CONFUSIONS = ("ɐəʌaɑ", "eɛɪi", "ɔoʊu", "ɾrɹ", "szʃʒ", "vʋw", "dɖtʈ", "nɳŋ")


def phonetic_similarity(left, right):
    if not left or not right:
        return None
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            cost = 0 if a == b else .35 if any(a in group and b in group for group in CONFUSIONS) else 1
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j-1] + cost))
        previous = current
    return 100 * (1 - previous[-1] / max(len(left), len(right)))


class Registry:
    def __init__(self, records=None, *, phonetic=False):
        self.entities = {}
        self.aliases = defaultdict(list)
        self.phonemes = {}
        self.use_phonetic = phonetic
        for entity in catalog() if records is None else records:
            if entity.id in self.entities:
                raise ValueError(f"Duplicate ID {entity.id}")
            self.entities[entity.id] = entity
            for alias in {normalize(entity.name), *(normalize(a) for a in entity.aliases)}:
                if not alias:
                    raise ValueError("Empty alias")
                self.aliases[alias].append(entity.id)
        self.aliases = dict(sorted(self.aliases.items()))
        for entity in self.entities.values():
            if f"city:{entity.city}" not in self.entities:
                raise ValueError(f"Missing city for {entity.id}")

    def public_code(self, identifier):
        code = identifier.split(":", 1)[-1]
        return "PUNE" if identifier == "rail:PA" else code

    def locations(self, city, kind):
        return tuple(e for e in self.entities.values() if e.city == city and e.kind == kind)

    def resolve(self, value, kind=None, city=None, exclude=None, stage="context"):
        query = normalize(value)
        identifier = value.strip().casefold()
        if ":" in identifier:
            prefix, code = identifier.split(":", 1)
            identifier = f"{prefix}:{code if prefix == 'city' else code.upper()}"
            if identifier in self.entities:
                e = self.entities[identifier]
                candidate = Candidate(e.id, e.name, e.kind, value, 100, None, 0, 100, "identifier")
                allowed = (not kind or e.kind in (kind, "city")) and e.id != exclude
                return Resolution(e.id if allowed else None, (candidate,), "identifier" if allowed else "incompatible_identifier")
            return Resolution(None, (), "unknown_identifier")
        if not query:
            return Resolution(None, (), "empty")
        exact = self.aliases.get(query, [])
        choices = [(query, 100.0, 0)] if exact else []
        if not exact and stage != "exact" and len(query) >= 4:
            choices = process.extract(query, list(self.aliases), scorer=fuzz.ratio, limit=20, score_cutoff=51)
        candidates = {}
        query_ipa = ipa(query) if choices and not exact and (stage == "phonetic" or stage == "context" and self.use_phonetic) else None
        for alias, lexical, _ in choices:
            phonetic = None
            if query_ipa:
                if alias not in self.phonemes:
                    self.phonemes[alias] = ipa(alias)
                phonetic = phonetic_similarity(query_ipa, self.phonemes[alias])
            for key in self.aliases[alias]:
                e = self.entities[key]
                compatible = not kind or e.kind in (kind, "city")
                if key == exclude or not compatible:
                    continue
                context = 0
                if stage == "context":
                    context = (6 if city == e.city else 0) + (4 if kind == e.kind else 0)
                score = max(lexical, (.28 * lexical + .72 * phonetic) if phonetic is not None else lexical)
                evidence = "alias" if exact else "phonetic" if score > lexical else "lexical"
                candidate = Candidate(key, e.name, e.kind, alias, lexical, phonetic, context, min(100, score + context), evidence)
                if key not in candidates or candidate.score > candidates[key].score:
                    candidates[key] = candidate
        ranked = tuple(sorted(candidates.values(), key=lambda c: (-c.score, -c.context, c.id))[:5])
        if not ranked:
            return Resolution(None, (), "no_match")
        first = ranked[0]
        if not exact and (first.score < 84 or len(query.split()) == 1 and len(query) < 6):
            return Resolution(None, ranked, "weak_match")
        if exact:
            cities = [candidate for candidate in ranked if candidate.kind == "city"]
            if len(cities) == 1 and all(self.entities[c.id].city == self.entities[cities[0].id].city
                                       for c in ranked):
                return Resolution(cities[0].id, ranked, cities[0].evidence)
        if len(ranked) > 1 and (first.score - ranked[1].score < (1 if exact else 5)) and first.context <= ranked[1].context + 4:
            return Resolution(None, ranked, "ambiguous")
        return Resolution(first.id, ranked, first.evidence)
