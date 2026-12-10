"""Stateful travel decisions and generation-scoped structured results."""

from dataclasses import asdict
from datetime import datetime
from time import monotonic_ns, perf_counter_ns
import asyncio
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .context import (ContextUpdate, canonical_city, contextual_update, interpretation_payload,
                      needs_interpreter, validate_interpretation)
from .parsing import Extraction, Intent, IST, Slots, date_month_hint, extract
from .registry import Registry, normalize
from .tools import Dispatcher, INTENT_TO_TOOL, MockTravel, Offer, Request, ToolResult, TravelCard
from .speculation import SearchDraft, request_for


class Clarification(BaseModel):
    slot: str
    question: str
    options: list[str] = Field(default_factory=list)
    attempts: int = 1
    exhausted: bool = False
    restart_allowed: bool = False
    allow_spell_or_type: bool = False
    candidates_from_evidence: bool = False
    awaiting_manual_recovery: bool = False
    candidate_names: list[str] = Field(default_factory=list)
    generation_id: int | None = None


class DialogueState(BaseModel):
    session_id: str
    turn_id: int = 0
    generation_id: int = 0
    intent: str | None = None
    mode: Literal["rail", "air"] | None = None
    confirmed: Slots = Field(default_factory=Slots)
    provisional: dict[str, str] = Field(default_factory=dict)
    evidence: dict[str, str] = Field(default_factory=dict)
    missing_required: list[str] = Field(default_factory=list)
    ambiguous_entities: dict[str, list[str]] = Field(default_factory=dict)
    pending_issues: dict[str, str] = Field(default_factory=dict)
    incomplete_fields: list[str] = Field(default_factory=list)
    previous_turns: list[int] = Field(default_factory=list)
    pending_clarification: Clarification | None = None
    clarification_attempts: dict[str, int] = Field(default_factory=dict)
    last_tool_result: ToolResult | None = None
    last_tool_generation_id: int | None = None
    active_search_generation_id: int | None = None
    journey_cities: dict[str, str] = Field(default_factory=dict)
    location_history: dict[str, dict[str, str]] = Field(default_factory=dict)
    slot_turns: dict[str, int] = Field(default_factory=dict)
    previous_journeys: list[Slots] = Field(default_factory=list)
    recent_turns: list[dict[str, str]] = Field(default_factory=list)
    last_update: ContextUpdate = Field(default_factory=ContextUpdate)
    comparing: bool = False
    comparison_pending: tuple[str, str] | None = None
    last_comparison: dict[str, ToolResult] = Field(default_factory=dict)


class StructuredResult(BaseModel):
    session_id: str
    turn_id: int
    generation_id: int
    committed_transcript: str
    reference_time: datetime
    intent: Intent
    effective_intent: str | None
    extraction: Extraction
    validated_slots: Slots
    entity_candidates: dict[str, list[dict]]
    canonical_entities: dict[str, str]
    dialogue_state: DialogueState
    clarification: Clarification | None = None
    tool_arguments: Request | None = None
    tool_result: ToolResult | None = None
    comparison_arguments: dict[str, Request] = Field(default_factory=dict)
    comparison_results: dict[str, ToolResult] = Field(default_factory=dict)
    referenced_result: TravelCard | Offer | None = None
    referenced_simulated: bool = False
    error: str | None = None
    latency_ms: dict[str, float]
    stage_clock_ns: dict[str, int] = Field(default_factory=dict)


ENTITY_SLOT = ("origin", "destination")
MAX_CLARIFICATION_ATTEMPTS = 3
AFFIRMATIVE = {"yes", "yes that one", "yes that only", "correct", "haan", "han", "wahi",
               "हाँ", "हां", "वही", "haan wahi", "yes please", "yes correct", "yes yes"}

QUESTIONS = {
    "intent": "Would you like to search for a train or a flight?",
    "origin": "Where are you leaving from?",
    "destination": "Where would you like to go?",
    "travel_date": "What date would you like to travel?",
    "pnr": "What is the 10-digit PNR?",
    "train_number": "What is the 5-digit train number?",
    "mode": "Is this for a train or a flight?",
}
ROUTE_INTENTS = {"search_trains", "search_flights", "compare_fares"}


def pending_entity_value(transcript):
    """Extract a short answer without stealing an unrelated slot update."""
    value = transcript.strip().strip(" \t\r\n.?!।,;:").strip()
    value = re.sub(r"^(?:actually|sorry|no|nahi|nahin|matlab)[,\s]+", "", value, flags=re.I)
    value = re.sub(r"^(?:it is|it's|destination is|destination|origin is|origin)\s+", "", value, flags=re.I)
    value = value.strip().strip(".?!।,;").strip()
    spelling = re.sub(r"^spell(?:ed)?\s+", "", value, flags=re.I)
    if re.fullmatch(r"[A-Za-z](?:[ .-]+[A-Za-z]){2,23}", spelling):
        return re.sub(r"[ .-]+", "", spelling)
    return value


class TravelDialogue:
    def __init__(self, session_id, registry=None, dispatcher=None, interpreter=None, debug=None):
        self.registry = registry or Registry()
        self.dispatcher = dispatcher or Dispatcher(MockTravel(self.registry))
        self.interpreter = interpreter
        self.debug = debug
        self.state = DialogueState(session_id=session_id)
        self.result = None

    def pending_answer(self, turn, parsed, previous, context, today):
        pending = previous.pending_clarification
        if not pending or not turn.transcript.strip() or parsed.intent.confidence == "unsupported_action":
            return None
        slot = pending.slot
        text = normalize(turn.transcript)
        values = parsed.slots.model_dump(exclude_none=True)
        if slot in ENTITY_SLOT and not values and not parsed.issues:
            if text in AFFIRMATIVE and len(pending.options) == 1:
                return ContextUpdate(action="CONFIRM", values={slot: pending.options[0]})
            kind = "station" if previous.mode == "rail" else "airport" if previous.mode == "air" else None
            identifier = self.registry.resolve(turn.transcript, kind=kind, stage="exact").selected
            if identifier and (not pending.options or identifier in pending.options or
                               identifier == "city:" + (canonical_city(previous, slot, self.registry) or "")):
                return ContextUpdate(action="SET", values={slot: identifier})
        if slot in ("travel_date", "return_date"):
            if not values and not parsed.issues and context.action == "KEEP" and context.reference == slot:
                established = getattr(previous.confirmed, slot)
                if established and established >= today:
                    return ContextUpdate(action="SET", values={slot: established}, reference=slot)
        if set(values) != {slot} or parsed.issues or slot not in ("travel_date", "return_date", "passengers", "travel_class"):
            return None
        evidence = normalize(parsed.evidence.get(slot, ""))
        if not evidence:
            return None
        pattern = re.escape(evidence)
        if slot in ("travel_date", "return_date"):
            pattern = r"(?:(?:yes|yeah|on|for) )*" + pattern
        elif slot == "passengers":
            pattern += r" (?:passengers?|people|tickets?|travellers?|travelers?)"
        if re.fullmatch(pattern + r"(?: please)?", text):
            return ContextUpdate(action="SET", values=values)
        return None

    def apply(self, turn, parsed, now, stage_clock=None, previous=None, contextual=None):
        resolution_ms = 0.0
        previous = previous if previous is not None else self.state
        recognized = parsed.intent.name
        previous_turns = [*previous.previous_turns, previous.turn_id][-12:] if previous.turn_id else []
        reason = getattr(turn, "reason", "")
        hard_failure = reason in {"missing_transcript", "incomplete_transcript"} or getattr(turn, "history_truncated", False)
        partial_evidence = reason == "timeout_without_resumed_segment" or getattr(turn, "used_partial", False)
        context = contextual or contextual_update(turn.transcript, previous, parsed, self.registry, now.date())
        answer = self.pending_answer(turn, parsed, previous, context, now.date()) if not hard_failure and (
            partial_evidence or context.action == "KEEP" and context.reference in {"travel_date", "return_date"}
        ) else None
        if hard_failure or (partial_evidence and answer is None):
            state = previous.model_copy(deep=True)
            state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
            state.incomplete_fields = list(parsed.slots.model_dump(exclude_none=True))
            state.provisional.update({key: parsed.evidence.get(key, turn.transcript) for key in state.incomplete_fields})
            question = "I missed part of that request. Could you repeat the complete request?"
            state.pending_issues["transcript"] = question
            attempts = min(MAX_CLARIFICATION_ATTEMPTS, previous.clarification_attempts.get("transcript", 0) + 1)
            state.clarification_attempts["transcript"] = attempts
            return state, {}, Clarification(slot="transcript", question=question, attempts=attempts,
                                             exhausted=attempts == MAX_CLARIFICATION_ATTEMPTS,
                                             restart_allowed=True, allow_spell_or_type=True,
                                             awaiting_manual_recovery=bool(previous.pending_clarification
                                                 and previous.pending_clarification.slot == "transcript"
                                                 and previous.pending_clarification.exhausted)), resolution_ms
        if (previous.intent not in ROUTE_INTENTS and previous.previous_journeys and
                recognized in ROUTE_INTENTS | {"modify_preferences"}):
            prior = previous.previous_journeys[-1]
            prior_mode = "rail" if (prior.origin or prior.destination or "").startswith("rail:") else "air"
            previous = previous.model_copy(update={
                "intent": "search_trains" if prior_mode == "rail" else "search_flights",
                "mode": prior_mode, "confirmed": prior, "pending_clarification": None,
                "pending_issues": {}, "provisional": {}, "ambiguous_entities": {},
            })
        context = answer or context
        state = previous.model_copy(deep=True)
        state.last_update = context
        state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
        initial_values = parsed.slots.model_dump(exclude_none=True) | context.values
        if context.action == "ACKNOWLEDGE" or (
            context.reference and context.action in {"SET", "KEEP"} and not previous.pending_clarification
            and not parsed.issues and all(getattr(previous.confirmed, k) == v for k, v in initial_values.items())
        ):
            parsed.intent.confidence = "unrelated"
            return state, {}, None, resolution_ms
        if context.action == "KEEP" and context.reference and not initial_values and previous.pending_clarification:
            parsed.intent.confidence = "unrelated"
            answered = context.reference in {"first_rail_result", "first_air_result"}
            return state, {}, None if answered else previous.pending_clarification, resolution_ms
        if recognized == "general_travel_query" and not initial_values and previous.intent in ROUTE_INTENTS:
            parsed.intent.confidence = "informational"
            return state, {}, None, resolution_ms
        if previous.comparison_pending and context.action != "NEW_JOURNEY":
            mode, role = previous.comparison_pending
            pending = previous.pending_clarification
            choice = context.values.get(role) or self.registry.resolve(
                pending_entity_value(turn.transcript), stage="exact").selected
            if normalize(turn.transcript) in AFFIRMATIVE and pending and len(pending.options) == 1:
                choice = pending.options[0]
            if pending and choice in pending.options:
                state.comparison_pending = None
                state.location_history.setdefault(mode, {})[role] = choice
                return state, {}, None, resolution_ms
            if not initial_values and not parsed.issues:
                return state, {}, pending, resolution_ms
        update = context.action in {"CLEAR", "CONFIRM", "REJECT", "CLARIFY"} or (
            bool(context.values) and context.action != "NEW_JOURNEY"
        ) or recognized in ("modify_preferences", "unsupported_or_unknown") or (
            previous.intent in ROUTE_INTENTS and parsed.slots.budget_paise is not None
            and recognized == "general_travel_query"
        )
        exact_reply = self.registry.resolve(turn.transcript.strip(), stage="exact").selected
        normalized_turn = normalize(turn.transcript)
        comparison = context.action == "COMPARE_MODES"
        if comparison:
            parsed.intent.clarification_required = False
            recognized = "search_trains"
            update = False
        mentions_rail = bool(re.search(r"\b(?:trains?|rail|railway)\b|रेल|ट्रेन", normalized_turn))
        mentions_air = bool(re.search(r"\bflights?\b|फ्लाइट|उड़ान", normalized_turn))
        explicit_mode = "rail" if mentions_rail and not mentions_air else "air" if mentions_air and not mentions_rail else None
        if comparison:
            explicit_mode = "rail"
        pending_slot = previous.pending_clarification.slot if previous.pending_clarification else None
        pending = previous.pending_clarification
        confirmed_candidate = None
        if pending_slot in ENTITY_SLOT and normalized_turn in AFFIRMATIVE:
            if len(pending.options) != 1:
                state = previous.model_copy(deep=True)
                state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
                prompt = pending.model_copy(update={"question": "Which of the listed locations did you mean?",
                                                    "generation_id": turn.generation_id})
                return state, {}, prompt, resolution_ms
            confirmed_candidate = pending.options[0]
            context = context.model_copy(update={"action": "CONFIRM", "reference": pending_slot})
        if pending_slot in ENTITY_SLOT and (exact_reply or confirmed_candidate):
            recognized = "modify_preferences"
            update = True
        if pending_slot == "mode" and explicit_mode and previous.intent:
            recognized = previous.intent
            update = True
        if previous.intent is None and recognized in ROUTE_INTENTS:
            update = False
        continuing_unclassified = previous.intent is None and pending_slot == "intent" and recognized in ROUTE_INTENTS
        parsed_values = initial_values.copy()
        if context.action == "CLARIFY" and context.reference == "candidate":
            role, candidate = next(iter(context.values.items()))
            state.ambiguous_entities[role] = [candidate]
            state.pending_issues[role] = f"Do you mean {self.registry.entities[candidate].name}?"
            parsed_values.pop(role, None)
        elif context.action == "REJECT" and pending:
            city = canonical_city(state, pending_slot, self.registry)
            kind = "station" if state.mode == "rail" else "airport"
            if len(pending.options) == 1:
                rejected = pending.options[0]
                city = city or self.registry.entities[rejected].city
                state.ambiguous_entities[pending_slot] = [entity.id for entity in self.registry.locations(city, kind)
                                                          if entity.id != rejected]
            else:
                state.ambiguous_entities[pending_slot] = pending.options
            name = self.registry.entities.get("city:" + city) if city else None
            state.pending_issues[pending_slot] = (f"Which {kind} in {name.name}?" if name else
                                                  f"Which {kind} would you prefer?")
        for key in context.values.keys() & {"travel_date", "return_date"}:
            parsed.issues.pop(key, None)
        parsed.issues.update(context.issues)
        if (previous.intent in ROUTE_INTENTS and not parsed_values and not parsed.issues and not pending_slot
                and parsed.intent.confidence == "no_rule" and context.action == "KEEP" and not parsed.reset):
            parsed.intent.confidence = "unrelated"
            state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
            return state, {}, None, resolution_ms
        if context.action == "NEW_JOURNEY":
            previous_journeys = [] if parsed.reset else [*previous.previous_journeys, previous.confirmed][-4:]
            state = DialogueState(session_id=previous.session_id, previous_journeys=previous_journeys)
        elif not update and not parsed.intent.clarification_required and not continuing_unclassified:
            if recognized not in ROUTE_INTENTS and previous.intent != recognized:
                if previous.intent in ROUTE_INTENTS:
                    state.previous_journeys = [*previous.previous_journeys, previous.confirmed][-4:]
                    state.confirmed = Slots()
                    state.provisional = {}
                    state.pending_issues = {}
                state.intent = recognized
        if comparison:
            state.comparing = True
        elif explicit_mode and recognized in {"search_trains", "search_flights"} and not pending_slot:
            state.comparing = False
        mode_switch = (not parsed.reset and previous.intent in ROUTE_INTENTS and previous.mode
                       and explicit_mode and previous.mode != explicit_mode
                       and not parsed.intent.clarification_required
                       and context.action != "NEW_JOURNEY"
                       and parsed.intent.confidence != "unsupported_action"
                       and recognized in {"search_trains", "search_flights", "modify_preferences"})
        if mode_switch:
            state.pending_clarification = None
            state.pending_issues = {}
            state.ambiguous_entities = {}
            state.provisional = {}
            state.comparison_pending = None
            if not comparison:
                state.comparing = False
            keep = {"travel_date", "return_date", "passengers", "adults", "children", "budget_paise",
                    "budget_per_person", "currency"}
            state.confirmed = previous.confirmed.model_copy(
                update={key: None for key in Slots.model_fields if key not in keep})
            state.evidence = {key: value for key, value in previous.evidence.items() if key in keep}
            for slot in ENTITY_SLOT:
                if slot in parsed_values:
                    continue
                city = canonical_city(previous, slot, self.registry)
                if city:
                    cached = self.registry.entities.get(previous.location_history.get(explicit_mode, {}).get(slot))
                    parsed_values[slot] = cached.id if cached and cached.city == city else "city:" + city
                elif slot in previous.provisional:
                    parsed_values[slot] = previous.provisional[slot]
            recognized = "search_trains" if explicit_mode == "rail" else "search_flights"
            update = False
            pending_slot = confirmed_candidate = exact_reply = None
        state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
        if mode_switch and not comparison:
            context = context.model_copy(update={"action": "SWITCH_MODE"})
        state.last_update = context

        if parsed.reset:
            return state, {}, Clarification(slot="intent", question="What trip would you like to plan?"), resolution_ms
        if parsed.intent.clarification_required:
            state.pending_issues["intent"] = QUESTIONS["intent"]
        elif not update:
            state.intent = recognized
            state.pending_issues.pop("intent", None)
        elif explicit_mode and previous.pending_clarification and previous.pending_clarification.slot == "mode":
            state.mode = explicit_mode
            state.pending_issues.pop("mode", None)

        state.mode = {"search_trains": "rail", "search_flights": "air"}.get(state.intent, explicit_mode or state.mode)
        if continuing_unclassified:
            for key in ENTITY_SLOT:
                if key not in parsed_values and key in previous.evidence:
                    parsed_values[key] = previous.evidence[key]
        if parsed.intent.confidence == "unsupported_action":
            parsed_values.clear()
        if pending_slot == "mode" and explicit_mode:
            for key in ENTITY_SLOT:
                if key not in parsed_values and key in previous.evidence:
                    parsed_values[key] = previous.evidence[key]
        if confirmed_candidate:
            parsed_values[pending_slot] = confirmed_candidate
        if pending_slot in ENTITY_SLOT and pending_slot not in parsed_values:
            if update and exact_reply:
                parsed_values[pending_slot] = exact_reply
            elif (not parsed_values and not parsed.issues and update
                  and parsed.intent.confidence != "unsupported_action"):
                value = pending_entity_value(turn.transcript) if context.action not in {"CLARIFY", "REJECT"} else ""
                if value and len(value.split()) <= 6:
                    # A short reply answers the pending entity slot; it is not
                    # a new unrelated request. Unknown names remain unresolved.
                    parsed_values[pending_slot] = value
        if pending_slot == "pnr" and re.fullmatch(r"[0-9]{10}", turn.transcript.strip()):
            parsed_values["pnr"] = turn.transcript.strip()
        if pending_slot == "train_number" and re.fullmatch(r"[0-9]{5}", turn.transcript.strip()):
            parsed_values["train_number"] = turn.transcript.strip()
        if pending_slot in ("budget_paise", "currency") and "budget_paise" not in parsed_values:
            retry = extract("budget " + turn.transcript, self.registry, now)
            if retry.slots.budget_paise and not retry.issues:
                parsed_values.update(budget_paise=retry.slots.budget_paise, currency="INR")

        if (update and not parsed_values and not parsed.issues and not context.clear
                and pending_slot in (None, "intent")
                and not (explicit_mode and pending_slot == "mode")):
            state.pending_issues["intent"] = (
                "I can help with train and flight searches, PNR status, fares and policies."
                if recognized == "unsupported_or_unknown" else "What travel preference would you like to change?"
            )
        elif (update and recognized == "unsupported_or_unknown" and parsed.intent.confidence == "unsupported_action"):
            state.pending_issues["intent"] = "I can search and quote simulated fares. What travel information do you need?"
        elif parsed_values and update and state.intent:
            state.pending_issues.pop("intent", None)

        confirmed = state.confirmed.model_dump(exclude_none=True)
        for key in context.clear:
            confirmed.pop(key, None)
            state.evidence.pop(key, None)
            state.provisional.pop(key, None)
            state.pending_issues.pop(key, None)
            if key in ENTITY_SLOT:
                state.journey_cities.pop(key, None)
        if state.mode and update and not any(key in parsed_values for key in ENTITY_SLOT):
            repair = re.search(r"^(?:actually\s*,?\s*)?(.+?)\s+(?:nahi|नहीं|instead of)[, ]+(.+)$",
                               turn.transcript, re.I)
            if repair:
                rejected, replacement = (value.strip(" .।") for value in repair.groups())
                if "instead of" in turn.transcript.casefold():
                    rejected, replacement = replacement, rejected
                kind = "airport" if state.mode == "air" else "station"
                old = self.registry.resolve(rejected, kind=kind, stage="exact").selected
                new = self.registry.resolve(replacement, kind=kind, stage="exact").selected
                if old and new:
                    slots = [slot for slot in ENTITY_SLOT if slot in confirmed and
                             (confirmed[slot] == old or old == "city:" + self.registry.entities[confirmed[slot]].city)]
                    if len(slots) == 1:
                        parsed_values[slots[0]] = replacement
        candidates = {}
        kind = "airport" if state.mode == "air" else "station" if state.mode == "rail" else None
        # A replacement may resolve an earlier ambiguous mention. Other confirmed slots survive.
        for key, value in parsed_values.items():
            state.pending_issues.pop(key, None)
            if key not in ENTITY_SLOT:
                if key.endswith("_time") and key.replace("_time", "_relation") not in parsed_values:
                    confirmed.pop(key.replace("_time", "_relation"), None)
                if key not in parsed.issues:
                    state.provisional.pop(key, None)
                    confirmed[key] = value
                    if value != getattr(previous.confirmed, key) or key not in state.evidence:
                        state.evidence[key] = parsed.evidence.get(key, turn.transcript)
                continue
            started = perf_counter_ns()
            if stage_clock is not None:
                stage_clock[f"entity_{key}_start"] = monotonic_ns()
            other = "origin" if key == "destination" else "destination"
            context_id = confirmed.get(key)
            current_entity = self.registry.entities.get(context_id)
            result = self.registry.resolve(value, kind=kind, city=current_entity.city if current_entity else None,
                                           exclude=confirmed.get(other) if other not in parsed_values else None)
            resolution_ms += (perf_counter_ns() - started) / 1e6
            if stage_clock is not None:
                stage_clock[f"entity_{key}_complete"] = monotonic_ns()
            candidates[key] = [asdict(candidate) for candidate in result.candidates]
            identifier = result.selected
            if identifier and kind and self.registry.entities[identifier].kind == "city":
                city = self.registry.entities[identifier].city
                state.journey_cities[key] = city
                known = self.registry.locations(city, kind)
                # Select a primary location only when the registry has one choice.
                if current_entity and current_entity.city == city and current_entity.kind == kind:
                    identifier = current_entity.id
                elif len(known) == 1:
                    identifier = known[0].id
                else:
                    identifier = None
                    confirmed.pop(key, None)
                    state.ambiguous_entities[key] = [entity.id for entity in known]
                    name = self.registry.entities[result.selected].name
                    state.pending_issues[key] = (f"Which {kind} in {name}?" if known else
                                                 f"I don't have a supported {kind} in {name}. Which {kind} should I check?")
            if identifier:
                confirmed[key] = identifier
                entity = self.registry.entities[identifier]
                state.journey_cities[key] = entity.city
                if state.mode and entity.kind == kind:
                    state.location_history.setdefault(state.mode, {})[key] = identifier
                state.provisional.pop(key, None)
                state.ambiguous_entities.pop(key, None)
                if identifier != getattr(previous.confirmed, key) or key not in state.evidence:
                    state.evidence[key] = parsed.evidence.get(key, turn.transcript)
            else:
                state.provisional[key] = value
                if key not in state.pending_issues:
                    # Weak fuzzy hits are not evidence for offering a candidate.
                    evidence_options = [c.id for c in result.candidates if c.score >= 70][:3]
                    if result.reason == "ambiguous" or result.reason == "weak_match" and evidence_options:
                        state.ambiguous_entities[key] = evidence_options
                    else:
                        state.ambiguous_entities[key] = []
                    state.pending_issues[key] = f"Which {kind or 'location'} did you mean by {value}?"

        if "passengers" in parsed_values and not {"adults", "children"} & parsed_values.keys():
            confirmed.pop("adults", None)
            confirmed.pop("children", None)
        if {"adults", "children"} & parsed_values.keys():
            total = confirmed.get("adults", 0) + confirmed.get("children", 0)
            if 0 < total <= 99 and ("passengers" not in parsed_values or parsed_values["passengers"] == total):
                confirmed["passengers"] = total
            else:
                state.pending_issues["passengers"] = "How many passengers in total?"
        state.confirmed = Slots(**confirmed)
        if state.mode != previous.mode:
            state.slot_turns["mode"] = turn.turn_id
            state.evidence["mode"] = turn.transcript
        for key in Slots.model_fields:
            if getattr(state.confirmed, key) != getattr(previous.confirmed, key):
                state.slot_turns[key] = turn.turn_id
        state.last_update = context.model_copy(update={
            "preserve": tuple(key for key in Slots.model_fields if getattr(previous.confirmed, key) is not None
                              and getattr(previous.confirmed, key) == getattr(state.confirmed, key)),
            "values": {key: value for key, value in confirmed.items() if getattr(previous.confirmed, key) != value},
        })
        if state.intent in ROUTE_INTENTS and (
            state.mode != previous.mode or state.confirmed != previous.confirmed or parsed.issues
            or any(key in state.pending_issues for key in ENTITY_SLOT)
        ):
            state.active_search_generation_id = None
            state.last_comparison = {}
        state.pending_issues.update(parsed.issues)
        for key in parsed.issues:
            state.provisional[key] = parsed.evidence.get(key, turn.transcript)

        required = ENTITY_SLOT + ("travel_date",) if state.intent in ROUTE_INTENTS else {
            "check_pnr_status": ("pnr",), "check_train_running_status": ("train_number",),
            "refund_query": ("pnr",), "cancellation_policy": (),
        }.get(state.intent, ())
        state.missing_required = [key for key in required if key not in confirmed or key in state.pending_issues]
        if state.intent in ("compare_fares", "cancellation_policy") and not state.mode:
            state.pending_issues["mode"] = QUESTIONS["mode"]
        if ("origin" in confirmed and "destination" in confirmed
                and confirmed["origin"] == confirmed["destination"]):
            state.pending_issues["destination"] = "What is your destination? It must differ from the origin."
        if state.intent in ROUTE_INTENTS and state.confirmed.travel_date and state.confirmed.travel_date < now.date():
            state.pending_issues["travel_date"] = "What date would you like to travel?"
        if state.confirmed.travel_date and state.confirmed.return_date and state.confirmed.return_date < state.confirmed.travel_date:
            state.pending_issues["return_date"] = "What is your return date? It must be on or after departure."
        if parsed_values:
            state.pending_issues.pop("selection", None)
        if parsed_values and all(key in parsed_values and key not in state.pending_issues
                                 for key in state.incomplete_fields):
            state.pending_issues.pop("transcript", None)
            state.incomplete_fields.clear()
        clarification = None
        if not state.intent or state.intent == "general_travel_query":
            clarification = Clarification(slot="intent", question=QUESTIONS["intent"])
        elif state.pending_issues:
            key = pending_slot if pending_slot in state.pending_issues else next(iter(state.pending_issues))
            question = state.pending_issues[key]
            clarification = Clarification(slot=key, question=question, options=state.ambiguous_entities.get(key, []))
        elif state.missing_required:
            key = state.missing_required[0]
            clarification = Clarification(slot=key, question=QUESTIONS[key])
        if clarification:
            attempts = min(MAX_CLARIFICATION_ATTEMPTS, state.clarification_attempts.get(clarification.slot, 0) + 1)
            state.clarification_attempts = {
                key: value for key, value in previous.clarification_attempts.items() if key != clarification.slot
            }
            state.clarification_attempts[clarification.slot] = attempts
            clarification.attempts = attempts
            clarification.exhausted = attempts >= MAX_CLARIFICATION_ATTEMPTS
            clarification.restart_allowed = True
            clarification.allow_spell_or_type = clarification.slot in ENTITY_SLOT + ("transcript", "request")
            clarification.candidates_from_evidence = bool(clarification.options)
            clarification.candidate_names = [self.registry.entities[code].name for code in clarification.options]
            clarification.generation_id = turn.generation_id
            clarification.awaiting_manual_recovery = bool(
                previous.pending_clarification and previous.pending_clarification.slot == clarification.slot
                and previous.pending_clarification.exhausted and clarification.exhausted)
        else:
            state.clarification_attempts = {}
        return state, candidates, clarification, resolution_ms

    def reference_result(self, state):
        reference = state.last_update.reference
        tools = list(state.last_comparison.values()) if state.last_comparison else (
            [state.last_tool_result] if state.active_search_generation_id == state.last_tool_generation_id else [])
        mode_tool = {"first_rail_result": "search_trains", "first_air_result": "search_flights"}.get(reference)
        successful = [tool for tool in tools if tool and not tool.error and (tool.cards or tool.offers)
                      and (not mode_tool or tool.tool == mode_tool)]
        rows = [(tool.simulated, card) for tool in successful
                for card in (tool.cards if not tool.simulated else [offer for offer in tool.offers if offer.leg == "outbound"])]
        if reference.startswith("first"):
            return rows[0] if len(successful) == 1 else None
        if (reference == "cheapest_result" and rows and len({sim for sim, _ in rows}) == 1
                and (not state.last_comparison or len(successful) == len(state.last_comparison))):
            def price(pair):
                card = pair[1]
                return card.fare_paise if isinstance(card, Offer) else card.total_fare_paise
            if all(price(row) is not None for row in rows):
                ordered = sorted(rows, key=price)
                if len(ordered) == 1 or price(ordered[0]) != price(ordered[1]):
                    return ordered[0]
        return None

    def comparison_requests(self, state):
        requests = {}
        for mode, kind in (("air", "airport"), ("rail", "station")):
            intent = "search_flights" if mode == "air" else "search_trains"
            common = {"travel_date", "return_date", "passengers", "adults", "children", "budget_paise",
                      "budget_per_person", "currency"}
            values = state.confirmed.model_dump(exclude_none=True, include=common)
            if mode == state.mode:
                values = state.confirmed.model_dump(exclude_none=True)
            for slot in ENTITY_SLOT:
                city = canonical_city(state, slot, self.registry)
                known = self.registry.locations(city, kind)
                cached = state.location_history.get(mode, {}).get(slot)
                options = [entity.id for entity in known]
                if cached in options:
                    values[slot] = cached
                elif len(options) == 1:
                    values[slot] = options[0]
                else:
                    name = self.registry.entities.get("city:" + city) if city else None
                    prompt = f"Which {kind} in {name.name}?" if name and options else (
                        f"I don't have a supported {kind} in {name.name}." if name else QUESTIONS[slot])
                    state.comparison_pending = (mode, slot)
                    return {}, Clarification(slot=slot, question=prompt, options=options,
                                             candidate_names=[self.registry.entities[key].name for key in options],
                                             candidates_from_evidence=bool(options), generation_id=state.generation_id)
            projected = state.model_copy(update={"mode": mode, "intent": intent, "confirmed": Slots(**values)})
            requests[mode] = request_for(projected)
        return requests, None

    async def consume(self, turn, current, reference=None, draft=None):
        if (turn.session_id != self.state.session_id or not current()
                or turn.turn_id <= self.state.turn_id or turn.generation_id <= self.state.generation_id):
            return None
        reference = reference or datetime.now(IST)
        if reference.tzinfo is None:
            raise ValueError("reference must be timezone aware")
        now = reference.astimezone(IST)
        stage_clock = {"extraction_start": monotonic_ns()}
        started = perf_counter_ns()
        previous = self.state
        trace = None
        if self.debug:
            trace = {"turn_id": turn.turn_id, "generation_id": turn.generation_id, "transcript": turn.transcript,
                     "raw_asr": [getattr(event, "raw", None) for event in getattr(turn, "raw_history", ())],
                     "turn_validation": {"reason": getattr(turn, "reason", None),
                                         "used_partial": getattr(turn, "used_partial", False),
                                         "history_truncated": getattr(turn, "history_truncated", False)},
                     "before": previous.model_dump(mode="json")}
        pending = previous.pending_clarification
        date_slot = pending.slot if pending and pending.slot in ("travel_date", "return_date") else None
        established = (getattr(self.state.confirmed, date_slot) if date_slot else None) or self.state.confirmed.travel_date
        month = date_month_hint(self.state.provisional.get(date_slot, "")) if date_slot else None
        parsed = await asyncio.to_thread(extract, turn.transcript, self.registry, now, turn.repairs,
                                         established_date=established, established_month=month, pending_date=date_slot)
        parse_ms = (perf_counter_ns()-started)/1e6
        stage_clock["extraction_complete"] = monotonic_ns()
        if not current():
            return None
        contextual = contextual_update(turn.transcript, previous, parsed, self.registry, now.date())
        interpreter_ms = None
        eligible = (not getattr(turn, "used_partial", False)
                    and not getattr(turn, "history_truncated", False)
                    and getattr(turn, "reason", "") not in {"missing_transcript", "incomplete_transcript",
                                                           "timeout_without_resumed_segment"}
                    and needs_interpreter(turn.transcript, previous, parsed, contextual))
        outcome = "not_needed" if not eligible else "disabled"
        model_input = model_output = None
        if eligible and self.interpreter:
            from voice_agent.providers import ProviderError
            interpretation_started = perf_counter_ns()
            try:
                model_input = interpretation_payload(turn.transcript, previous, self.registry, now)
                async with asyncio.timeout(3):
                    plan = await self.interpreter.interpret(model_input)
                if trace is not None:
                    model_output = plan.model_dump(mode="json")
                validated = validate_interpretation(plan, turn.transcript, previous, self.registry)
                outcome = "applied" if validated else "rejected"
                contextual = validated or contextual
            except ProviderError as exc:
                outcome = str(exc)
            except TimeoutError:
                outcome = "timeout"
            except ValidationError:
                outcome = "invalid_schema"
            interpreter_ms = (perf_counter_ns()-interpretation_started)/1e6
        if eligible and contextual.action == "KEEP":
            contextual = ContextUpdate(action="CLARIFY", issues={
                "selection": "Which part of the journey would you like to change?"})
        if trace is not None:
            trace.update(extraction=parsed.model_dump(mode="json"), proposed=contextual.model_dump(mode="json"),
                         interpreter={"outcome": outcome, "input": model_input, "output": model_output,
                                      "elapsed_ms": interpreter_ms})
            self.debug("travel_dialogue_before_merge", **trace)
        if not current() or self.state is not previous:
            return None
        started = perf_counter_ns()
        stage_clock["dialogue_start"] = monotonic_ns()
        state, candidates, clarification, entity_ms = await asyncio.to_thread(
            self.apply, turn, parsed, now, stage_clock, previous, contextual)
        stage_clock["dialogue_complete"] = monotonic_ns()
        if (not current() or turn.turn_id <= self.state.turn_id
                or turn.generation_id <= self.state.generation_id or self.state is not previous):
            return None
        dialogue_ms = (perf_counter_ns()-started)/1e6 - entity_ms
        if state.last_update.action != "ACKNOWLEDGE":
            state.pending_clarification = clarification
        self.state = state
        self.result = None
        if trace is not None:
            self.debug("travel_dialogue_after_merge", turn_id=turn.turn_id, generation_id=turn.generation_id,
                       state=state.model_dump(mode="json"), validated_update=state.last_update.model_dump(mode="json"),
                       candidates=candidates)
        request = result = error = None
        comparison_arguments, comparison_results = {}, {}
        tool_ms = 0.0
        tool = INTENT_TO_TOOL.get(state.intent)
        dispatch = parsed.intent.confidence not in {"unrelated", "informational"}
        if state.comparing and not clarification and dispatch and state.intent in ROUTE_INTENTS:
            started = perf_counter_ns()
            stage_clock["tool_start"] = monotonic_ns()
            try:
                comparison_arguments, clarification = self.comparison_requests(state)
            except ValidationError:
                clarification = Clarification(slot="request", question="Could you confirm the route, dates and passengers?")
            if comparison_arguments and current():
                state.active_search_generation_id = None
                results = await asyncio.gather(*(self.dispatcher.run(item, now, current)
                                                 for item in comparison_arguments.values()))
                comparison_results = dict(zip(comparison_arguments, results, strict=True))
            tool_ms = (perf_counter_ns()-started)/1e6
            stage_clock["tool_complete"] = monotonic_ns()
        elif tool and not clarification and dispatch:
            started = perf_counter_ns()
            try:
                request = request_for(state)
            except ValidationError:
                error = "invalid_request"
                clarification = Clarification(slot="request", question="Could you confirm the route, dates and passenger counts?")
            else:
                if state.intent in ROUTE_INTENTS:
                    state.active_search_generation_id = None
                stage_clock["tool_start"] = monotonic_ns()
                if draft:
                    result = await draft.for_final(request, turn.generation_id, now, current)
                if result is None and current():
                    result = await self.dispatcher.run(request, now, current)
                stage_clock["tool_complete"] = monotonic_ns()
                error = result.error if result else None
            tool_ms = (perf_counter_ns()-started)/1e6
        if not current() or self.state is not state:
            return None
        if result:
            state.last_tool_result = result
            state.last_tool_generation_id = turn.generation_id
            if not result.error and (result.cards or result.offers):
                state.active_search_generation_id = turn.generation_id
        referenced = None
        if state.last_update.reference in {"first_result", "cheapest_result", "first_rail_result", "first_air_result"}:
            referenced = self.reference_result(state)
            if not referenced:
                question = {"first_result": "Which mode's first result do you mean?",
                            "cheapest_result": "I can't identify a single cheapest option from the available fares."}.get(
                                state.last_update.reference, "There are no matching results for that mode.")
                clarification = Clarification(slot="selection", question=question, generation_id=turn.generation_id)
        if comparison_results:
            state.last_comparison = comparison_results
            if any(not item.error and (item.cards or item.offers) for item in comparison_results.values()):
                state.active_search_generation_id = turn.generation_id
        if parsed.intent.confidence != "unrelated" or state.last_update.action == "ACKNOWLEDGE":
            state.recent_turns = [*state.recent_turns, {"user": turn.transcript[:240],
                "assistant_question": clarification.question if clarification else ""}][-6:]
        if state.last_update.action != "ACKNOWLEDGE":
            state.pending_clarification = clarification
        slots = state.confirmed.model_copy(deep=True)
        self.result = StructuredResult(
            session_id=state.session_id, turn_id=turn.turn_id, generation_id=turn.generation_id,
            committed_transcript=turn.transcript, reference_time=now,
            intent=parsed.intent, effective_intent=parsed.intent.name if parsed.intent.confidence == "informational" else state.intent,
            extraction=parsed, validated_slots=slots, entity_candidates=candidates,
            canonical_entities={key: getattr(slots, key) for key in ENTITY_SLOT if getattr(slots, key)},
            dialogue_state=state.model_copy(deep=True), clarification=clarification,
            tool_arguments=request, tool_result=result, error=error, stage_clock_ns=stage_clock,
            comparison_arguments=comparison_arguments, comparison_results=comparison_results,
            referenced_simulated=referenced[0] if referenced else False,
            referenced_result=referenced[1] if referenced else None,
            latency_ms={"extraction": parse_ms, "entity_resolution": entity_ms, "dialogue": max(0, dialogue_ms),
                        "tool": tool_ms, **({"context_interpreter": interpreter_ms} if interpreter_ms is not None else {})},
        )
        if trace is not None:
            self.debug("travel_dialogue_complete", turn_id=turn.turn_id, generation_id=turn.generation_id,
                       after=state.model_dump(mode="json"), dispatch=(request.model_dump(mode="json") if request else
                           {mode: req.model_dump(mode="json") for mode, req in comparison_arguments.items()}),
                       clarification=clarification.model_dump(mode="json") if clarification else None,
                       error=error, comparison_errors={mode: tool.error for mode, tool in comparison_results.items()})
        return self.result


class LiveTravel:
    """Phase 4 callback adapter. One cancellable job per room."""

    def __init__(self, on_result=None, *, phonetic=False, speculate=False, provider_factory=None, interpreter=None):
        self.registry = Registry(phonetic=phonetic)
        self.on_result = on_result
        self.interpreter = interpreter
        self.provider = provider_factory(self.registry) if provider_factory else None
        self.dispatcher = Dispatcher(self.provider, timeout=7, registry=self.registry) if self.provider else None
        self.dialogues = {}
        self.tasks = {}
        self.response_handlers = {}
        self.speculate = speculate
        self.drafts = {}
        self.emitters = {}

    def open(self, room, on_result=None, emit=None, debug=None):
        self.dialogues[room] = TravelDialogue(room, self.registry, self.dispatcher, self.interpreter, debug)
        if self.speculate and emit:
            self.emitters[room] = emit
        if on_result:
            self.response_handlers[room] = on_result

    def invalidate_draft(self, room, generation, replacement=None):
        draft = self.drafts.get(room)
        if not draft:
            return
        if generation != draft.generation or (replacement is not None and normalize(replacement) != draft.text):
            self.drafts.pop(room).discard("stale_generation" if generation != draft.generation else "revised_partial")

    def stage(self, room, generation, raw, current, reference=None):
        if not self.speculate or room not in self.dialogues or not current():
            return
        self.invalidate_draft(room, generation, raw)
        if room not in self.drafts:
            emit = self.emitters.get(room, lambda *a, **kw: None)
            self.drafts[room] = SearchDraft(self.dialogues[room], generation, raw,
                                          reference or datetime.now(IST), current, emit)

    def commit(self, turn, current):
        room = turn.session_id
        if room not in self.dialogues or not current():
            return
        old = self.tasks.get(room)
        if old:
            old[1].cancel()
        dialogue = self.dialogues[room]
        draft = self.drafts.pop(room, None)

        async def consume():
            from .providers import provider_debug
            token = None
            if dialogue.debug:
                def record_provider(event, **fields):
                    dialogue.debug(event, turn_id=turn.turn_id, generation_id=turn.generation_id, **fields)
                token = provider_debug.set(record_provider)
            try:
                return await dialogue.consume(turn, current, draft=draft)
            finally:
                if token is not None:
                    provider_debug.reset(token)
                if draft and draft.outcome is None:
                    draft.discard("unused_at_commit")

        task = asyncio.create_task(consume())
        self.tasks[room] = (turn.generation_id, task)
        def done(completed):
            if draft and draft.outcome is None:
                draft.discard("cancelled_at_commit")
            self.finished(room, completed, current)

        task.add_done_callback(done)

    def finished(self, room, task, current):
        existing = self.tasks.get(room)
        owns_job = existing is not None and existing[1] is task
        if owns_job:
            self.tasks.pop(room)
        if task.cancelled() or task.exception() is not None:
            return
        result = task.result()
        handler = self.response_handlers.get(room, self.on_result)
        if handler and owns_job and result and current():
            handler(result)

    def interrupt(self, event):
        draft = self.drafts.get(event.session_id)
        if draft and draft.generation == event.generation_id:
            self.drafts.pop(event.session_id).discard("interrupted")
        job = self.tasks.get(event.session_id)
        if job and job[0] == event.generation_id:
            job[1].cancel()

    def close(self, room):
        draft = self.drafts.pop(room, None)
        if draft:
            draft.discard("room_closed")
        self.emitters.pop(room, None)
        job = self.tasks.pop(room, None)
        if job:
            job[1].cancel()
        self.dialogues.pop(room, None)
        self.response_handlers.pop(room, None)

    def snapshot(self, room, current):
        dialogue = self.dialogues.get(room)
        if not dialogue or not dialogue.state.generation_id or not current(dialogue.state.generation_id):
            return None
        result = dialogue.result
        if not result:
            job = self.tasks.get(room)
            if not job or job[0] != dialogue.state.generation_id or job[1].done():
                return None
        state = result.dialogue_state if result else dialogue.state
        slots = result.validated_slots if result else state.confirmed
        data = result.model_dump(mode="json") if result else {
            "pending": True,
            "generation_id": state.generation_id,
            "dialogue_state": {"mode": state.mode},
            "validated_slots": slots.model_dump(mode="json"),
        }
        data["active_search_generation_id"] = state.active_search_generation_id
        data["journey_slots"] = {}
        slot_values = slots.model_dump(mode="json")
        for key, value in slot_values.items():
            if key == "pnr":
                continue
            status = ("ambiguous" if state.ambiguous_entities.get(key) else "provisional" if key in state.provisional
                      else "confirmed" if value is not None else "missing")
            data["journey_slots"][key] = {"value": value, "status": status,
                "source": state.evidence.get(key) or state.provisional.get(key),
                "last_updated_turn": state.slot_turns.get(key),
                "canonical_id": value if key in ENTITY_SLOT and value in self.registry.entities else None}
        entities = {slot: self.registry.entities.get(getattr(slots, slot)) for slot in ENTITY_SLOT}
        data["journey_cities"] = {}
        for slot, entity in entities.items():
            if not entity:
                selected = self.registry.resolve(state.provisional.get(slot, ""), stage="exact").selected
                entity = self.registry.entities.get(selected or "")
            city = canonical_city(state, slot, self.registry)
            if city:
                data["journey_cities"][slot] = self.registry.entities["city:" + city].name
            elif entity:
                data["journey_cities"][slot] = entity.name
        data["canonical_names"] = {slot: entity.name for slot, entity in entities.items() if entity}
        data["journey_slots"]["mode"] = {"value": state.mode,
            "status": "confirmed" if state.mode else "missing", "source": state.evidence.get("mode"),
            "last_updated_turn": state.slot_turns.get("mode"), "canonical_id": None}
        for slot in ENTITY_SLOT:
            city = canonical_city(state, slot, self.registry)
            data["journey_slots"][slot + "_city"] = {
                **data["journey_slots"][slot], "value": data["journey_cities"].get(slot),
                "status": "confirmed" if city else "missing", "canonical_id": "city:" + city if city else None,
            }
        return data
