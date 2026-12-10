"""Deterministic, evidence-preserving parsing for the bounded travel domain."""

from datetime import date, datetime, timedelta
from decimal import Decimal
import re
import unicodedata
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from .registry import normalize

IST = ZoneInfo("Asia/Kolkata")
INTENTS = (
    "search_trains", "search_flights", "check_pnr_status", "check_train_running_status",
    "compare_fares", "cancellation_policy", "refund_query", "modify_preferences",
    "general_travel_query", "unsupported_or_unknown",
)
PATTERNS = {
    "check_pnr_status": r"\bpnr\b|पी\s*एन\s*आर",
    "check_train_running_status": r"running status|train status|where is (?:my |the )?train|train (?:late|kahan)|ट्रेन कहाँ|ट्रेन(?: [0-9]{5})? की स्थिति",
    "compare_fares": r"compare|fare comparison|तुलना|मुकाबला",
    "refund_query": r"refund|रिफंड|पैसे वापस|paise (?:wapas|vapas)",
    "cancellation_policy": r"cancellation|cancel(?:lation)? policy|रद्द करने|कैंसिल",
    "modify_preferences": r"\b(?:actually|sorry|instead|nahi|matlab|change|rather)\b|की जगह|ki jagah|नहीं|बदल",
    "search_trains": r"\b(?:train|trains|rail|railway|tatkal|sleeper|berth|railgaadi)\b|ट्रेन|रेल|गाड़ी|तत्काल",
    "search_flights": r"\b(?:flight|flights|fly|airport|plane|airfare)\b|फ्लाइट|उड़ान|हवाई",
    "general_travel_query": r"baggage|luggage|visa|airport transfer|check.in|travel|यात्रा|सामान",
}
UNSUPPORTED = r"\b(?:bitcoin|weather|stock|crypto|write code|book it now|pay now|cancel my booking)\b|भुगतान करो"


class Intent(BaseModel):
    name: str
    alternatives: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    confidence: str
    clarification_required: bool = False


class Slots(BaseModel):
    origin: str | None = None
    destination: str | None = None
    travel_date: date | None = None
    return_date: date | None = None
    departure_time: str | None = None
    arrival_time: str | None = None
    departure_relation: Literal["before", "after"] | None = None
    arrival_relation: Literal["before", "after"] | None = None
    passengers: int | None = Field(default=None, ge=1, le=99)
    adults: int | None = Field(default=None, ge=0, le=99)
    children: int | None = Field(default=None, ge=0, le=99)
    budget_paise: int | None = Field(default=None, ge=1)
    budget_per_person: bool | None = None
    currency: str | None = None
    travel_class: str | None = None
    seat: str | None = None
    train_number: str | None = Field(default=None, pattern=r"^[0-9]{5}$")
    flight_number: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,3}[0-9]{1,4}$")
    pnr: str | None = Field(default=None, pattern=r"^[0-9]{10}$")


class Extraction(BaseModel):
    intent: Intent
    slots: Slots
    evidence: dict[str, str]
    issues: dict[str, str]
    reset: bool = False


def classify(text):
    normalized = normalize(text)
    if re.search(UNSUPPORTED, normalized):
        return Intent(name="unsupported_or_unknown", confidence="unsupported_action", evidence=[text])
    hits = {name: match.group() for name, pattern in PATTERNS.items() if (match := re.search(pattern, normalized))}
    if not hits:
        return Intent(name="unsupported_or_unknown", confidence="no_rule")
    # A PNR can be an argument to a refund, not the user's requested action.
    name = "refund_query" if "refund_query" in hits else next(iter(hits))
    if name == "modify_preferences" and not re.search(
        r"\b(?:nahi|instead|rather|change)\b|की जगह|ki jagah|नहीं|बदल", normalized
    ):
        name = next((i for i in ("search_trains", "search_flights") if i in hits), name)
    ambiguous = name in ("search_trains", "search_flights") and {"search_trains", "search_flights"} <= hits.keys()
    return Intent(name=name, alternatives=[key for key in hits if key != name],
                  confidence="ambiguous_rules" if ambiguous else "rule_match",
                  evidence=list(hits.values()), clarification_required=ambiguous)


UNITS = {
    **dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(20))),
    **dict(zip("शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस".split(), range(20))),
    "ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "पांच": 5, "छः": 6, "che": 6, "chhe": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10,
    "gyarah": 11, "barah": 12, "pandrah": 15, "pandra": 15, "atharah": 18,
}
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
TENS.update(dict(zip("बीस तीस चालीस पचास साठ सत्तर अस्सी नब्बे".split(), range(20, 100, 10))))
TENS.update({"bees": 20, "tees": 30, "chalis": 40, "pachas": 50})
SCALES = {"hundred": 100, "sau": 100, "सौ": 100, "thousand": 1000, "hazaar": 1000, "hazar": 1000,
          "हजार": 1000, "lakh": 100000, "लाख": 100000}
FRACTIONS = {"dedh": Decimal("1.5"), "डेढ़": Decimal("1.5"),
             "डेढ": Decimal("1.5"), "dhai": Decimal("2.5"), "ढाई": Decimal("2.5")}
HALF = {"saadhe", "sadhe", "साढ़े", "साढे"}
MONTHS = "january february march april may june july august september october november december".split()
MONTH_INDEX = {m: i for i, m in enumerate(MONTHS, 1)}
MONTH_INDEX.update({m[:3]: i for i, m in enumerate(MONTHS, 1)})
MONTH_INDEX.update(dict(zip("जनवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(), range(1, 13))))
MONTH_INDEX.update(dict(zip(
    "janvari farvari march aprail mai joon julai agast sitambar aktubar navambar disambar".split(), range(1, 13)
)))
MONTH_INDEX.update({"sept": 9, "जन्वरी": 1, "फ़रवरी": 2, "सितम्बर": 9, "अक्तूबर": 10,
                    "नवम्बर": 11, "दिसम्बर": 12, "decembar": 12, "december": 12})
EN_ORDINALS = dict(zip(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth "
    "fifteenth sixteenth seventeenth eighteenth nineteenth twentieth".split(), range(1, 21)
))
EN_ORDINALS["thirtieth"] = 30
DATE_WORDS = UNITS | TENS | EN_ORDINALS | dict(zip(
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस इकतीस".split(),
    (*range(21, 30), 31)
)) | dict(zip("ikkees bais teis chaubees pachis chhabbees sattais atthais untees iktees".split(),
              (*range(21, 30), 31))) | {"पन्द्रह": 15, "पंद्रा": 15}
WEEK = "monday tuesday wednesday thursday friday saturday sunday".split()
WEEKDAY = {name: i for i, name in enumerate(WEEK)}
WEEKDAY.update(dict(zip("सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार".split(), range(7))))
TOKEN = re.compile(r"[0-9]+(?:[,\.][0-9]+)*|[^\W\d_][\w\u0900-\u097f]*", re.UNICODE)
NEGATION = r"(?:\bnahi\b|\bnahin\b|\bnot\b|नहीं|नही)"


def digits(text):
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)


def numbers(text):
    """Yield (value, start, end), leaving unrecognized and ambiguous text intact."""
    tokens = list(TOKEN.finditer(digits(text)))
    index = 0
    while index < len(tokens):
        start = index
        total = amount = Decimal(0)
        last = ""
        half = False
        recognized = False
        while index < len(tokens):
            match = tokens[index]
            if index > start and not re.fullmatch(r"[\s-]*", text[tokens[index-1].end():match.start()]):
                break
            word = normalize(match.group())
            # Normalize nukta variants without silently changing a numeric value.
            if word in {"डेढ", "ढाई"}:
                value = FRACTIONS[word]
            elif word in UNITS or word in TENS or word in FRACTIONS:
                value = UNITS.get(word, TENS.get(word, FRACTIONS.get(word)))
            elif match.group()[0].isdigit():
                raw = match.group()
                if "," in raw and not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?", raw):
                    break
                value = Decimal(raw.replace(",", ""))
            else:
                value = None
            if word in HALF and not recognized:
                half = True
            elif value is not None:
                if last in ("unit", "digit") or last == "ten" and (value >= 10 or match.group()[0].isdigit()):
                    break
                amount += value + (Decimal(".5") if half else 0)
                half = False
                last = "ten" if word in TENS else "digit" if match.group()[0].isdigit() else "unit"
                recognized = True
            elif word in SCALES and last != "scale":
                scale = SCALES[word]
                if scale == 100:
                    amount = (amount or 1) * scale
                else:
                    total += (amount or 1) * scale
                    amount = Decimal(0)
                last = "scale"
                recognized = True
            elif word == "and" and last == "scale" and index + 1 < len(tokens):
                pass
            else:
                break
            index += 1
        if recognized:
            yield total + amount, tokens[start].start(), tokens[index-1].end()
        if index == start:
            index += 1


MONTH_PATTERN = "|".join(sorted(MONTH_INDEX, key=len, reverse=True))
DAY_WORD_PATTERN = "|".join(sorted(DATE_WORDS, key=len, reverse=True))
DAY_PATTERN = (
    rf"(?:\d{{1,3}}(?:st|nd|rd|th)?|(?:twenty|thirty)[ -](?:{DAY_WORD_PATTERN})|{DAY_WORD_PATTERN})"
)
DATE_PAT = re.compile(
    rf"(?<!\w)(?:(?P<relative>(?:the\s+)?day after tomorrow|today|tomorrow|yesterday|aaj|kal|"
    rf"parso[n]?|parsu|आज|कल|परसों|परसो)|"
    rf"in\s+(?P<days>{DAY_PATTERN})\s+days?|(?P<days_hi>{DAY_PATTERN})\s+(?:din\s+baad|दिन\s+बाद)|"
    rf"(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})|"
    rf"(?P<numeric>\d{{1,2}}(?P<sep>[/.-])\d{{1,2}}(?:(?P=sep)\d{{2,4}})?)(?![\d/.-]\d)|"
    rf"(?P<day_first>{DAY_PATTERN})\s+(?:(?:of|ki|की|tareekh|tarikh|तारीख|तारीख़)\s+)*(?P<month_after>{MONTH_PATTERN})"
    rf"(?:\s+(?P<year_after>\d{{4}})(?!\w))?|"
    rf"(?P<month_first>{MONTH_PATTERN})\s+(?:(?:the|ki|की)\s+)?(?P<day_after>{DAY_PATTERN})"
    rf"(?:(?:,\s*|\s+)(?P<year_first>\d{{4}})(?!\w))?(?:\s+(?:tareekh|tarikh|तारीख़?)(?!\w))?|"
    rf"(?:(?P<week_prefix>next|this|agle|agli|agla|iss|is|अगले|अगली|इस)\s+)?"
    rf"(?P<weekday>{'|'.join(WEEKDAY)})|"
    rf"(?P<day_only>(?:on\s+(?:the\s+)?|the\s+)\d{{1,2}}(?:st|nd|rd|th)"
    rf"(?!\s+(?:(?:of|ki|की)\s+)?(?:{MONTH_PATTERN})(?!\w))))(?!\w)",
    re.IGNORECASE,
)


def date_number(raw):
    token = raw.casefold()
    if re.fullmatch(r"\d{1,3}(?:st|nd|rd|th)?", token):
        digit = re.match(r"\d+", token).group()
        value = int(digit)
        suffix = token[len(digit):]
        expected = "th" if 11 <= value % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
        if not suffix or suffix == expected:
            return value
    parts = re.split("[ -]", token)
    if len(parts) == 2 and parts[0] in ("twenty", "thirty") and 1 <= DATE_WORDS.get(parts[1], 0) <= 9:
        return DATE_WORDS[parts[0]] + DATE_WORDS[parts[1]]
    return DATE_WORDS[token]


def calendar_date(today, day, month, year=None):
    if year is not None:
        return date(year, month, day)
    # A leap year validates the month/day pair before looking for an occurrence.
    date(2000, month, day)
    for year in range(today.year, min(today.year + 9, 10000)):
        try:
            chosen = date(year, month, day)
        except ValueError:  # February 29 in a non-leap year.
            continue
        if chosen >= today:
            return chosen
    raise ValueError("No future occurrence")


def date_month_hint(raw):
    match = re.fullmatch(rf"(?:(?:yeah|yes|on|in|haan)[, ]+)*(?P<month>{MONTH_PATTERN})",
                         raw.strip(" .!?।"), re.I)
    return MONTH_INDEX[match["month"].casefold()] if match else None


def date_value(raw, today, established_date=None, established_month=None):
    match = DATE_PAT.fullmatch(digits(raw).strip())
    if not match:
        raise ValueError("Unrecognized date")
    fields = match.groupdict()
    if relative := fields["relative"]:
        token = relative.casefold().removeprefix("the ")
        offsets = {"yesterday": -1, "today": 0, "aaj": 0, "आज": 0,
                   "tomorrow": 1, "kal": 1, "कल": 1}
        return today + timedelta(days=offsets.get(token, 2))
    if number := fields["days"] or fields["days_hi"]:
        return today + timedelta(days=date_number(number))
    if weekday := fields["weekday"]:
        delta = (WEEKDAY[weekday.casefold()] - today.weekday()) % 7
        prefix = (fields["week_prefix"] or "").casefold()
        if prefix in {"this", "is", "iss", "इस"}:
            delta = WEEKDAY[weekday.casefold()] - today.weekday()
        else:
            delta = delta or 7
        return today + timedelta(days=delta)
    if fields["iso"]:
        return date.fromisoformat(fields["iso"])
    if fields["numeric"]:
        day, month, *years = fields["numeric"].split(fields["sep"])
        if years and len(years[0]) != 4:
            raise ValueError("Use a four-digit year")
        return calendar_date(today, int(day), int(month), int(years[0]) if years else None)
    if fields["day_only"]:
        day = date_number(digits(raw.split()[-1]))
        if established_month:
            return calendar_date(today, day, established_month)
        if not established_date:
            raise ValueError("No established month")
        return date(established_date.year, established_date.month, day)
    month = fields["month_after"] or fields["month_first"]
    day = fields["day_first"] or fields["day_after"]
    year = fields["year_after"] or fields["year_first"]
    return calendar_date(today, date_number(day), MONTH_INDEX[month.casefold()], int(year) if year else None)


TAIL = r"\b(?:today|tomorrow|yesterday|kal|aaj|parso|next|agle|on|budget|under|for|at|in the|morning|evening|tonight|return|after|before|instead|please|chahiye|jaana|jana|jane|jaani|chale|travel|ticket[s]?|passenger[s]?)\b|कल|आज|बजट|जाना|चाहिए|सुबह|शाम"
WORD_AFTER_ROUTE = re.compile(TAIL, re.I)
ROUTE_SUFFIX = re.compile(
    r"(?:^|\s+)(?:the day after tomorrow|ke liye|के लिए|jaane wali|जाने वाली|"
    r"(?:(?:ki|की|ka|का)\s+)?(?:trains?|flights?|ट्रेन|फ्लाइट|उड़ान))"
    r"(?=\s|[,;.!?।]|$)", re.I,
)


def route_text(raw):
    # Constrain fuzzy retrieval to a route phrase, never the entire transcript.
    head = DATE_PAT.split(raw, maxsplit=1)[0]
    head = WORD_AFTER_ROUTE.split(ROUTE_SUFFIX.split(head, maxsplit=1)[0], 1)[0]
    head = re.split(r"[,;!?।]|\s+(?=\d)", head, maxsplit=1)[0]
    return head.strip(" .:-")


def routes(text, registry, correction):
    if correction:
        pieces = re.split(NEGATION, text, flags=re.I)
        if len(pieces) > 1:
            text = pieces[-1].lstrip(" ,")
    result = {}
    if correction and (explicit := re.search(
        r"\b(origin|departure airport|destination|arrival airport)\s+(?:from\s+.+?\s+)?to\s+(.+)",
        text, re.I,
    )):
        role = "origin" if explicit[1].casefold() in ("origin", "departure airport") else "destination"
        value = route_text(explicit[2])
        return {role: value} if value else {}
    # Railway/airport identifiers are also accepted as role-marked values.
    match = re.search(r"\b(?:from|leaving)\s+(.+)$|\borigin\s*[:=]?\s+(.+)$", text, re.I)
    if match:
        meaningful = re.split(r"\s+(?:to|तक|को)\s+", match[1] or match[2], maxsplit=1, flags=re.I)
        result["origin"] = route_text(meaningful[0])
        if len(meaningful) > 1:
            result["destination"] = route_text(meaningful[1])
    else:
        match = re.search(r"\s+(?:se|से)(?!\w)\s*(.*)$", text, re.I)
        if match and not re.match(r"(?:कम|ज्यादा|ज़्यादा|less|more)\b", match[1]):
            before = text[:match.start()]
            aliases = list(re.finditer(r"[\w\u0900-\u097f:]+", before))
            for width in range(min(7, len(aliases)), 0, -1):
                candidate = before[aliases[-width].start():].strip()
                if normalize(candidate) in registry.aliases or ":" in candidate:
                    result["origin"] = candidate
                    break
            if "origin" not in result and aliases:
                stripped = re.split(r"\b(?:mujhe|kal|actually|sorry|train|flight|from|aaj)\b|मुझे|कल|आज", before, flags=re.I)[-1]
                if stripped.strip() and len(stripped.split()) <= 6:
                    result["origin"] = stripped.strip(" ,")
            destination = route_text(match[1])
            destination = re.split(r"\s+(?:tak|तक|ko|को)\s*$", destination, flags=re.I)[0].strip()
            if destination:
                result["destination"] = destination
        else:
            match = re.search(r"(?:\bto\b|के लिए|\bdestination\b)\s+(.+)", text, re.I)
            if match and not DATE_PAT.match(match[1]) and not re.match(
                r"\d|(?:" + "|".join((*UNITS, *TENS, *HALF, *FRACTIONS)) + r")(?!\w)", match[1], re.I
            ):
                result["destination"] = route_text(match[1])
    return {key: value for key, value in result.items() if value}


def extract(text, registry, reference: datetime, repair_markers=(), *, established_date=None, established_month=None, pending_date=None):
    if reference.tzinfo is None:
        raise ValueError("reference must be timezone aware")
    today = reference.astimezone(IST).date()
    raw_text = text
    text = digits(text)
    intent = classify(text)
    correction = intent.name == "modify_preferences" or bool(repair_markers)
    slots, evidence, issues = {}, {}, {}

    def put(key, value, raw, start=None):
        if start is None:
            start = text.find(raw)
        evidence[key] = raw_text[start:start+len(raw)] if start >= 0 else raw
        slots[key] = value

    for key, value in routes(text, registry, correction).items():
        put(key, value, value)
    dates = list(DATE_PAT.finditer(text))
    date_answer_slot = pending_date if not {"origin", "destination"} & slots.keys() else None
    if date_answer_slot and not dates and date_month_hint(text):
        issues[date_answer_slot] = "Which day of that month would you like to travel?"
        evidence[date_answer_slot] = raw_text
    for match in dates:
        before = text[max(0, match.start()-24):match.start()]
        key = "return_date" if re.search(r"return|wapas|वापसी|लौटना", before, re.I) else date_answer_slot or "travel_date"
        if key in slots or key in issues:
            issues[key] = "Which travel date should I use?"
            continue
        try:
            value = date_value(match.group(), today, established_date, established_month)
            if value < today:
                raise ValueError()
            put(key, value, match.group(), match.start())
        except (ValueError, KeyError, OverflowError):
            issues[key] = "What is the correct travel date?"

    identifier_spans = []
    for key, pattern in (
        ("pnr", r"(?:\bpnr\b|पीएनआर)\s*(?:number|नंबर)?\s*[:#-]?\s*([0-9][0-9 -]{3,17})"),
        ("train_number", r"(?:train|ट्रेन)\s*(?:number|no\.?|नंबर)?\s*[:#-]?\s*(\d{5})(?!\d)"),
        ("flight_number", r"\b(?:flight|फ्लाइट)\s*(?:number|no\.?)?\s*([A-Za-z0-9]{2,3}\s*\d{1,4})\b"),
    ):
        match = re.search(pattern, text, re.I)
        if match and not any(match.start(1) < d.end() and match.end(1) > d.start() for d in dates):
            identifier_spans.append(match.span(1))
            value = re.sub(r"[ -]", "", match[1]).upper()
            if key == "pnr" and len(value) != 10:
                issues[key] = "What is the 10-digit PNR?"
            elif key != "flight_number" or any(c.isalpha() for c in value):
                put(key, value, match[1].strip(), match.start(1))

    def money(value, start, end):
        return (bool(re.search(r"(?:budget(?:\s+(?:is|of|to))?|under|below|up to|maximum|बजट|₹|inr|rs\.?)\s*$", text[:start], re.I))
                or bool(re.match(r"\s*(?:rupees?|inr|rs\.?\b|रुपये|रुपए|रुपया)", text[end:], re.I)))

    for value, start, end in numbers(text):
        if any(start < m.end() and end > m.start() for m in dates):
            continue
        if any(start < upper and end > lower for lower, upper in identifier_spans):
            continue
        before, after = text[:start], text[end:]
        if money(value, start, end) or (
            "budget_paise" in evidence and re.search(r"(?:\bor\b|\bya\b|या)\s*$", before, re.I)
        ):
            previous = evidence.get("budget_paise")
            if previous and Decimal(slots["budget_paise"]) != value*100 and not re.search(NEGATION, before, re.I):
                issues["budget_paise"] = f"Is your budget {previous} or {text[start:end]}?"
            elif value > 0 and value*100 == int(value*100):
                put("budget_paise", int(value*100), text[start:end], start)
                put("currency", "INR", text[start:end], start)
                scope = re.search(r"per (?:passenger|person|ticket)|each|प्रति यात्री", text[end:end+45], re.I)
                if scope:
                    put("budget_per_person", True, scope.group(), end+scope.start())
                elif re.search(r"total|overall|कुल", text[max(0,start-24):end+30], re.I):
                    put("budget_per_person", False, text[start:end], start)
            else:
                issues["budget_paise"] = "What is your budget in rupees?"
            continue
        for key, suffix in (
            ("adults", r"adults?\b|वयस्क"), ("children", r"children\b|child\b|kids?\b|बच्च[ेोंा]"),
            ("passengers", r"passengers?\b|tickets?\b|seats?\b|people\b|यात्र[ीि]|टिकट|लोग"),
        ):
            if re.match(r"\s*(?:" + suffix + r")", after, re.I):
                if re.match(r"\s*\w+\s*" + NEGATION, after, re.I):
                    break
                if not 0 <= value <= 99 or value != int(value) or key == "passengers" and value == 0:
                    issues[key] = "How many passengers are travelling?"
                elif key in slots and slots[key] != int(value):
                    issues[key] = "How many passengers are travelling?"
                else:
                    put(key, int(value), text[start:end], start)
                break
    currency_match = re.search(r"(?<!\w)(USD|EUR|GBP|dollars?|euros?)(?!\w)|[$€£]", text, re.I)
    if currency_match:
        token = currency_match.group().lower()
        currency = "USD" if token in ("$", "usd", "dollar", "dollars") else "EUR" if token in ("€", "eur", "euro", "euros") else "GBP"
        put("currency", currency, currency_match.group())
        issues["currency"] = "The simulated fares use INR. What is your budget in rupees?"
    elif "budget_paise" in slots:
        issues.pop("currency", None)

    if "adults" in slots or "children" in slots:
        count = slots.get("adults", 0) + slots.get("children", 0)
        if "passengers" in slots and slots["passengers"] != count or count > 99:
            issues["passengers"] = "How many passengers in total?"
        elif count and "adults" in slots and "children" in slots:
            put("passengers", count, f"{evidence['adults']} adults and {evidence['children']} children")

    preferences = (
        ("morning", r"morning|subah|सुबह"), ("afternoon", r"afternoon|dopahar|दोपहर"),
        ("evening", r"evening|shaam|sham|शाम"), ("night", r"night|raat|रात|tonight"),
    )
    time_matches = [(m.start(), m.end(), label) for label, pattern in preferences
                    for m in re.finditer(r"(?<!\w)(?:" + pattern + r")(?!\w)", text, re.I)]
    for m in re.finditer(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(am|pm|बजे|baje)|(?<!\d)(\d{1,2}):(\d{2})(?!\d)", text, re.I):
        hour, minute = int(m[1] or m[4]), int(m[2] or m[5] or 0)
        marker = (m[3] or "").lower()
        if minute >= 60 or hour >= 24 or marker in ("am", "pm") and not 1 <= hour <= 12:
            issues["departure_time"] = "What departure time should I use?"
            continue
        if marker in ("am", "pm"):
            hour = hour % 12 + (12 if marker == "pm" else 0)
        elif hour <= 12:
            nearby = next((mode for start, end, mode in time_matches if abs(m.start()-end) <= 18 or abs(start-m.end()) <= 18), None)
            if nearby in ("afternoon", "evening", "night"):
                hour = hour % 12 + 12
            elif nearby == "morning":
                hour %= 12
            elif marker:
                issues["departure_time"] = "Is that time in the morning or evening?"
        time_matches.append((m.start(), m.end(), f"{hour:02}:{minute:02}"))
    # Written hours become the same canonical time as an hour ending in :00.
    for label, start, end in numbers(text):
        if not 1 <= label <= 12 or label != int(label):
            continue
        tail = text[end:]
        prefix = text[max(0, start-10):start]
        context = re.match(r"\s+(?:in the )?(?:morning|evening|tonight|afternoon|सुबह|शाम)", tail, re.I)
        if context and re.search(r"\b(?:at|by|after|before)\s*$", prefix, re.I):
            hour = int(label) % 12 + (12 if re.search("evening|tonight|afternoon|शाम", context.group(), re.I) else 0)
            time_matches.append((start, end, f"{hour:02}:00"))
    for start, end, mode in sorted(time_matches):
        key = "arrival_time" if re.search(r"arrival|arriv(?:e|es|ing)|reach|पहुंच", text[max(0,start-25):start], re.I) else "departure_time"
        if key not in slots or ":" in mode or correction and ":" not in slots[key]:
            put(key, mode, text[start:end], start)
            bound = re.search(r"\b(after|before|by)\s*$", text[max(0,start-20):start], re.I)
            if bound and ":" in mode:
                put(key.replace("_time", "_relation"), "after" if bound[1].lower() == "after" else "before", bound[1])

    for key, choices in (("travel_class", {"sleeper": r"sleeper|स्लीपर", "3ac": r"\b(?:3\s*ac|3a|ac\s*3\s*tier)\b|third ac|थर्ड एसी",
                                           "2ac": r"\b(?:2\s*ac|2a|ac\s*2\s*tier)\b|second ac", "economy": r"economy|इकोनॉमी", "business": r"business class"}),
                         ("seat", {"window": r"window|खिड़की", "aisle": r"aisle", "lower": r"lower berth|नीचे की बर्थ",
                                   "upper": r"upper berth|ऊपर की बर्थ"})):
        for value, pattern in choices.items():
            if match := re.search(pattern, text, re.I):
                put(key, value, match.group())

    reset = normalize(text) in {"start over", "reset", "new trip", "forget this trip", "फिर से शुरू करो"}
    return Extraction(intent=intent, slots=Slots(**slots), evidence=evidence, issues=issues, reset=reset)
