"""Bounded conversational updates resolved against the current journey."""

from datetime import date
import re
from typing import Literal

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from .parsing import DAY_PATTERN, calendar_date, date_month_hint, date_number, digits, numbers
from .registry import normalize


class ContextUpdate(BaseModel):
    action: Literal["SET", "KEEP", "CLEAR", "CONFIRM", "REJECT", "SWITCH_MODE",
                    "COMPARE_MODES", "NEW_JOURNEY", "ACKNOWLEDGE", "CLARIFY"] = "KEEP"
    values: dict = Field(default_factory=dict)
    clear: tuple[str, ...] = ()
    preserve: tuple[str, ...] = ()
    issues: dict[str, str] = Field(default_factory=dict)
    reference: str | None = None


ACK = re.compile(r"(?:(?:okay|ok|cool|all right|alright|thanks|thank you(?: so much)?|hi|hello|hey|namaste|धन्यवाद|नमस्ते)\s*)+")
SAME = re.compile(r"(?:the )?same (?:date|day|month|tareekh|destination|origin|(?:date )?\d{1,2}(?:st|nd|rd|th)|(?:first|fifteenth))|usi din|वही दिन|उसी दिन|same tareekh|wahi|वही|to the same place")
REPAIR = r"(?:actually|instead|rather|sorry|matlab|make it|change it to|की जगह|नहीं|बदल)"
DAY_REPLY = re.compile(
    rf"(?:(?:actually|please|on|the|same|same date|same month)\s+)*(?P<day>{DAY_PATTERN})", re.I
)


def compare_requested(text, state):
    comparison = re.search(r"\b(?:compar\w*|versus|vs|tulna|compare)\b|तुलना|मुकाबला", text)
    rail = re.search(r"\b(?:trains?|rail(?:way)?)\b|ट्रेन|रेल", text)
    air = re.search(r"\b(?:flights?|airplane|plane)\b|फ्लाइट|उड़ान", text)
    return bool(comparison and (rail and air or state.mode and re.search(r"\b(?:both|dono)\b|दोनों", text)))


def canonical_city(state, slot, registry):
    entity = registry.entities.get(getattr(state.confirmed, slot) or "")
    if entity is not None:
        return entity.city
    city = state.journey_cities.get(slot)
    if city:
        return city
    selected = registry.resolve(state.provisional.get(slot, ""), stage="exact").selected
    entity = registry.entities.get(selected or "")
    return entity.city if entity else None


def contextual_update(text, state, parsed, registry, today):
    raw = text.strip()
    utterance = normalize(raw)
    pending = state.pending_clarification
    slot = pending.slot if pending else None
    values = parsed.slots.model_dump(exclude_none=True)
    if parsed.reset or re.search(r"\b(?:new|separate|another) (?:flight|train|trip|journey|search)\b", utterance):
        return ContextUpdate(action="NEW_JOURNEY")
    if ACK.fullmatch(utterance):
        return ContextUpdate(action="ACKNOWLEDGE")
    if slot == "selection" and state.last_update.reference == "first_result":
        if re.fullmatch(r"(?:the |first )?(?:train|rail|trains|ट्रेन)(?: one)?", utterance):
            return ContextUpdate(action="KEEP", reference="first_rail_result")
        if re.fullmatch(r"(?:the |first )?(?:flight|flights|air|फ्लाइट)(?: one)?", utterance):
            return ContextUpdate(action="KEEP", reference="first_air_result")
    if compare_requested(utterance, state):
        return ContextUpdate(action="COMPARE_MODES")
    if slot in ("origin", "destination"):
        if re.match(r"^(?:yes|haan|हाँ)\b", utterance) and re.search(r"\b(?:no|not|nahi|nahin)\b|नहीं", utterance):
            return ContextUpdate(action="CLARIFY", issues={slot: pending.question}, reference="mixed_confirmation")
        if re.fullmatch(r"no|no thanks|not that one|nahi|nahin|नहीं", utterance):
            return ContextUpdate(action="REJECT", reference=slot)
        ranked = re.fullmatch(r"(?:the )?(first|second|third|1st|2nd|3rd)(?: one)?", utterance)
        if ranked:
            index = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}[ranked[1]]
            if index < len(pending.options):
                return ContextUpdate(action="CONFIRM", values={slot: pending.options[index]}, reference=slot)
        same = re.fullmatch(r"(?:the )?same (.+)|(.+) se hi", utterance)
        if same:
            phrase = same[1] or same[2]
            candidate = registry.resolve(phrase, stage="exact").selected
            if candidate:
                return ContextUpdate(action="SET", values={slot: candidate}, reference=slot)
        if re.fullmatch(r"(?:that (?:airport|station)|wahi|वही)", utterance) and len(pending.options) == 1:
            return ContextUpdate(action="CONFIRM", values={slot: pending.options[0]}, reference=slot)
        if pending.options:
            # Confirm a near match only within the candidates already shown.
            scored = sorted(((max(fuzz.ratio(utterance, normalize(alias)) for alias in
                                  (registry.entities[key].name, key.split(":")[-1], *registry.entities[key].aliases)),
                              key) for key in pending.options), reverse=True)
            code = scored[0][1].split(":")[-1].casefold()
            last = utterance.split()[-1] if utterance.split() else ""
            if len(last) >= 4 and len(code) == len(last):
                prefix = utterance.rsplit(" ", 1)[0] if " " in utterance else ""
                city = registry.entities["city:" + registry.entities[scored[0][1]].city]
                if not prefix or prefix in {normalize(name) for name in (city.name, *city.aliases)}:
                    scored = sorted(((max(score, fuzz.ratio(last, key.split(":")[-1].casefold())), key)
                                     for score, key in scored), reverse=True)
            if scored[0][0] >= 73 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 8):
                exact = registry.resolve(raw, stage="exact").selected
                if not exact and not values:
                    return ContextUpdate(action="CLARIFY", values={slot: scored[0][1]}, reference="candidate")
    if not state.confirmed.travel_date and not values.get("travel_date") and any(
        key in values for key in ("origin", "destination")
    ):
        partial = re.search(rf"\bon (?:the )?(?P<day>{DAY_PATTERN})$", utterance, re.I)
        if partial:
            try:
                if 1 <= date_number(partial["day"]) <= 31:
                    return ContextUpdate(action="CLARIFY", issues={"travel_date": "Which month?"},
                                         reference="travel_date", values={})
            except (ValueError, KeyError):
                pass
    if slot in ("travel_date", "return_date") or state.confirmed.travel_date:
        date_slot = slot if slot in ("travel_date", "return_date") else "travel_date"
        established = getattr(state.confirmed, date_slot)
        month = date_month_hint(raw)
        partial = state.provisional.get(date_slot, "")
        saved = DAY_REPLY.fullmatch(digits(normalize(partial))) or (
            re.search(rf"\bon (?:the )?(?P<day>{DAY_PATTERN})$", digits(normalize(partial))) if partial else None
        )
        if month and saved:
            try:
                value = calendar_date(today, date_number(saved["day"]), month)
                return ContextUpdate(action="SET", values={date_slot: value}, reference=date_slot)
            except (ValueError, KeyError):
                return ContextUpdate(action="CLARIFY", issues={date_slot: "Which valid day of that month?"})
        same_day = re.fullmatch(r"(?:the )?same (?:(?:date|day)[, ]+)?(.+)", utterance)
        if not values and SAME.fullmatch(utterance) and established:
            if not same_day or not DAY_REPLY.fullmatch(same_day[1]):
                return ContextUpdate(action="KEEP", reference=date_slot)
        if date_slot not in values:
            short = DAY_REPLY.fullmatch(digits(utterance))
            if short:
                try:
                    day = date_number(short["day"])
                    if not 1 <= day <= 31:
                        raise ValueError()
                    if established:
                        value = date(established.year, established.month, day)
                        if value < today:
                            raise ValueError()
                        return ContextUpdate(action="SET", values={date_slot: value}, reference=date_slot)
                    return ContextUpdate(action="CLARIFY", issues={date_slot: "Which month?"}, reference=date_slot)
                except (ValueError, KeyError):
                    return ContextUpdate(action="CLARIFY", issues={date_slot: "What is the correct travel date?"})
    if state.mode:
        route = re.fullmatch(
            rf"(?:{REPAIR}\s+)(?:make it\s+)?(.+?)\s+to\s+(.+?)(?:\s+instead)?", utterance)
        if route and "origin" not in values:
            origin, destination = (registry.resolve(part, stage="exact").selected for part in route.groups())
            if origin and destination:
                return ContextUpdate(action="SET", values={"origin": origin, "destination": destination})
    if state.mode:
        there = re.fullmatch(r"(?:from there|wahan se|वहाँ से)(?: to (.+))?", utterance)
        if there:
            city = canonical_city(state, "destination", registry)
            if city:
                old = state.confirmed.destination or "city:" + city
                destination = registry.resolve(there[1], stage="exact").selected if there[1] else None
                if destination:
                    return ContextUpdate(action="SET", values={"origin": old, "destination": destination},
                                         reference="destination")
                return ContextUpdate(action="CLARIFY", issues={"destination": "Where would you like to go from there?"},
                                     values={"origin": old}, clear=("destination",), reference="destination")
    if state.mode and not values and not parsed.issues:
        if SAME.fullmatch(utterance) and (slot not in ("origin", "destination") or utterance not in {"wahi", "वही"}):
            return ContextUpdate(action="KEEP", reference="journey")
        party = re.fullmatch(r"(?:make it|change it to) (.+)|(.+) (?:kar do|कर दो)", utterance)
        if party:
            found = list(numbers(party[1] or party[2]))
            if len(found) == 1 and found[0][1:] == (0, len(party[1] or party[2])):
                count = found[0][0]
                if 1 <= count <= 99 and count == int(count):
                    return ContextUpdate(action="SET", values={"passengers": int(count)}, reference="party")
        location = re.fullmatch(rf"{REPAIR}\s+(?:make it\s+)?(.+?)(?:\s+instead)?", utterance)
        if location:
            selected = registry.resolve(location[1], stage="exact").selected
            if selected:
                return ContextUpdate(action="SET", values={slot if slot in ("origin", "destination")
                                                           else "destination": selected}, reference="destination")
        explicit_same = re.fullmatch(r"(?:the )?same (.+)|(.+) se hi", utterance)
        if explicit_same:
            place = registry.resolve(explicit_same[1] or explicit_same[2], stage="exact").selected
            if place and registry.entities[place].city in {
                canonical_city(state, role, registry) for role in ("origin", "destination")
            }:
                return ContextUpdate(action="KEEP", reference="journey")
        if re.fullmatch(r"(?:the )?(?:first|cheaper|cheapest) one", utterance) and state.active_search_generation_id:
            return ContextUpdate(action="KEEP", reference="cheapest_result" if "cheap" in utterance else "first_result")
        if re.fullmatch(r"that (?:airport|station)", utterance):
            locations = [(role, getattr(state.confirmed, role)) for role in ("origin", "destination")
                         if getattr(state.confirmed, role)]
            if len(locations) == 1:
                return ContextUpdate(action="KEEP", reference=locations[0][0])
            return ContextUpdate(action="CLARIFY", issues={"selection": "Do you mean the origin or destination?"})
        if re.fullmatch(r"(?:remove|clear|drop|forget|no) (?:the |my )?(?:budget(?: limit)?|price limit)", utterance):
            return ContextUpdate(action="CLEAR", clear=("budget_paise", "budget_per_person", "currency"))
        if re.fullmatch(r"(?:one way(?: only)?|no return(?: trip)?|remove (?:the )?return date)", utterance):
            return ContextUpdate(action="CLEAR", clear=("return_date",))
        if re.fullmatch(r"(?:any class|any cabin|any departure time|no class preference)", utterance):
            return ContextUpdate(action="CLEAR", clear=("departure_time", "departure_relation")
                                 if "time" in utterance else ("travel_class", "seat"))
    return ContextUpdate(action="SET" if values else "KEEP")


class InterpretedUpdate(BaseModel):
    """The hosted adapter can propose operations, never canonical IDs or provider facts."""

    model_config = {"extra": "forbid", "strict": True}
    action: Literal["SET", "KEEP", "CLEAR", "CONFIRM", "REJECT", "SWITCH_MODE",
                    "COMPARE_MODES", "NEW_JOURNEY", "ACKNOWLEDGE", "CLARIFY"]
    intent: Literal["search_flights", "search_trains", "compare_modes", "modify_preferences", "unknown"]
    updates: list["EvidenceEdit"] = Field(max_length=3)
    preserve: list[Literal["origin", "destination", "travel_date", "return_date", "passengers",
                           "travel_class", "budget_paise", "departure_time"]] = Field(max_length=8)
    clear: list[Literal["return_date", "travel_class", "budget_paise", "departure_time"]] = Field(max_length=4)
    references: list[Literal["origin", "destination", "journey", "date", "results"]] = Field(max_length=5)
    ambiguities: list[Literal["origin", "destination", "travel_date", "transport", "reference"]] = Field(max_length=5)
    clarification_needed: bool


class EvidenceEdit(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    slot: Literal["origin", "destination", "travel_date", "return_date", "passengers",
                  "travel_class", "budget_paise", "departure_time"]
    evidence: str = Field(min_length=1, max_length=100)


def needs_interpreter(text, state, parsed, update):
    if not state.mode or parsed.reset or update.action != "KEEP" or update.reference or parsed.issues:
        return False
    if parsed.slots.model_dump(exclude_none=True) or parsed.intent.confidence == "unsupported_action":
        return False
    normalized = normalize(text)
    return bool(re.search(rf"{REPAIR}|\b(?:switch|prefer|leav\w*|depart\w*|same|other|both|faster|earlier)\b|वही|बदल", normalized))


def interpretation_payload(text, state, registry, now):
    def redact(value):
        return re.sub(r"[^\s@]+@[^\s@]+|\b[0-9][0-9 .+-]{5,}[0-9]\b", "[redacted]", value[:350])

    pending = state.pending_clarification
    slots = state.confirmed.model_dump(mode="json", exclude={"pnr", "flight_number", "train_number"})
    for role in ("origin", "destination"):
        entity = registry.entities.get(slots[role] or "")
        slots[role] = entity.name if entity else None
        city = canonical_city(state, role, registry)
        slots[role + "_city"] = registry.entities["city:" + city].name if city else None
    return {"utterance": redact(text), "journey": {"mode": state.mode, **slots},
            "pending_slot": pending.slot if pending else None,
            "latest_question": redact(pending.question) if pending else None,
            "candidates": pending.candidate_names[:6] if pending else [],
            "recent_turns": [{key: redact(value) for key, value in row.items()} for row in state.recent_turns[-4:]],
            "reference_date": now.date().isoformat(), "timezone": "Asia/Kolkata"}


def validate_interpretation(plan, text, state, registry):
    """Accept cited, exact entity evidence only when the utterance supports its role."""
    utterance = normalize(text)
    pending = state.pending_clarification.slot if state.pending_clarification else None
    if plan.action == "SET" and plan.intent in {"modify_preferences", "search_flights", "search_trains"} \
            and not plan.clarification_needed and not plan.clear:
        values = {}
        for edit in plan.updates:
            if edit.slot not in ("origin", "destination") or edit.slot in values:
                return None
            phrase = normalize(edit.evidence)
            if not phrase or not re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", utterance):
                return None
            role_cue = (r"\b(?:from|out of|origin|depart(?:ing)?(?: from)?|leav(?:e|ing)(?: from| out of)?)\b"
                        if edit.slot == "origin" else r"\b(?:to|into|destination|arriv(?:e|ing)(?: in)?)\b")
            if pending != edit.slot and not re.search(rf"{role_cue}\s+{re.escape(phrase)}(?!\w)", utterance):
                return None
            kind = "station" if state.mode == "rail" else "airport"
            candidate = registry.resolve(edit.evidence, kind=kind, stage="exact").selected
            if not candidate:
                return None
            values[edit.slot] = candidate
        if values:
            return ContextUpdate(action="SET", values=values, reference="hosted_evidence")
    if (plan.action == "COMPARE_MODES" and plan.intent == "compare_modes" and not plan.updates and not plan.clear
            and re.search(r"\b(?:both|faster|quicker|slower|versus|difference)\b", utterance)
            and re.search(r"\b(?:train|rail|railway)\b", utterance)
            and re.search(r"\b(?:flight|fly|plane)\b", utterance)):
        return ContextUpdate(action="COMPARE_MODES", reference="hosted_evidence")
    if plan.action == "CLARIFY" and plan.clarification_needed and not plan.updates and not plan.clear:
        return ContextUpdate(action="CLARIFY", issues={"selection": "Which part of the journey would you like to change?"})
    return None
