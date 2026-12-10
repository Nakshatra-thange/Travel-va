"""Stateful travel decisions and generation-scoped structured results."""

from dataclasses import asdict
from datetime import datetime
from time import monotonic_ns, perf_counter_ns
import asyncio
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .parsing import Extraction, Intent, IST, Slots, date_month_hint, extract
from .registry import Registry, normalize
from .tools import Dispatcher, INTENT_TO_TOOL, MockTravel, Request, ToolResult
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
    error: str | None = None
    latency_ms: dict[str, float]
    stage_clock_ns: dict[str, int] = Field(default_factory=dict)


ENTITY_SLOT = ("origin", "destination")
MAX_CLARIFICATION_ATTEMPTS = 3
AFFIRMATIVE = {"yes", "yes that one", "yes that only", "correct", "haan", "han", "wahi",
               "हाँ", "हां", "वही", "haan wahi", "yes please"}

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
    def __init__(self, session_id, registry=None, dispatcher=None):
        self.registry = registry or Registry()
        self.dispatcher = dispatcher or Dispatcher(MockTravel(self.registry))
        self.state = DialogueState(session_id=session_id)
        self.result = None

    def apply(self, turn, parsed, now, stage_clock=None, previous=None):
        resolution_ms = 0.0
        previous = previous if previous is not None else self.state
        recognized = parsed.intent.name
        previous_turns = [*previous.previous_turns, previous.turn_id][-12:] if previous.turn_id else []
        if (getattr(turn, "reason", "") in ("timeout_without_resumed_segment", "missing_transcript",
                                                   "incomplete_transcript")
                or getattr(turn, "history_truncated", False) or getattr(turn, "used_partial", False)):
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
        update = recognized in ("modify_preferences", "unsupported_or_unknown") or (
            previous.intent in ROUTE_INTENTS and parsed.slots.budget_paise is not None
            and recognized == "general_travel_query"
        )
        exact_reply = self.registry.resolve(turn.transcript.strip(), stage="exact").selected
        normalized_turn = normalize(turn.transcript)
        mentions_rail = bool(re.search(r"\b(?:trains?|rail|railway)\b|रेल|ट्रेन", normalized_turn))
        mentions_air = bool(re.search(r"\bflights?\b|फ्लाइट|उड़ान", normalized_turn))
        explicit_mode = "rail" if mentions_rail and not mentions_air else "air" if mentions_air and not mentions_rail else None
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
        if pending_slot in ENTITY_SLOT and (exact_reply or confirmed_candidate):
            recognized = "modify_preferences"
            update = True
        if pending_slot == "mode" and explicit_mode and previous.intent:
            recognized = previous.intent
            update = True
        continuing_unclassified = previous.intent is None and pending_slot == "intent" and recognized in ROUTE_INTENTS
        state = previous.model_copy(deep=True)
        parsed_values = parsed.slots.model_dump(exclude_none=True)
        if (previous.intent in ROUTE_INTENTS and not parsed_values and not parsed.issues and not pending_slot
                and parsed.intent.confidence == "no_rule" and not parsed.reset):
            parsed.intent.confidence = "unrelated"
            state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns
            return state, {}, None, resolution_ms
        if parsed.reset:
            state = DialogueState(session_id=previous.session_id)
        elif not update and not parsed.intent.clarification_required and not continuing_unclassified:
            different_route = all(key in parsed_values for key in ENTITY_SLOT) and any(
                normalize(parsed_values[key]) != normalize(previous.evidence.get(key, "")) for key in ENTITY_SLOT)
            new_journey = re.search(r"\bnew (?:flight|train|trip|journey|search)\b", normalized_turn)
            if previous.intent != recognized or different_route or new_journey:
                state = DialogueState(session_id=previous.session_id)
                if recognized not in ROUTE_INTENTS:
                    state.active_search_generation_id = previous.active_search_generation_id
        mode_switch = (not parsed.reset and previous.intent in ROUTE_INTENTS and previous.mode
                       and explicit_mode and previous.mode != explicit_mode
                       and not parsed.intent.clarification_required
                       and not all(key in parsed_values for key in ENTITY_SLOT)
                       and parsed.intent.confidence != "unsupported_action"
                       and recognized in {"search_trains", "search_flights", "modify_preferences"})
        if mode_switch:
            state = DialogueState(session_id=previous.session_id)
            keep = {"travel_date", "return_date", "passengers", "adults", "children", "budget_paise",
                    "budget_per_person", "currency"}
            state.confirmed = previous.confirmed.model_copy(
                update={key: None for key in Slots.model_fields if key not in keep})
            state.evidence = {key: value for key, value in previous.evidence.items() if key in keep}
            for slot in ENTITY_SLOT:
                if slot in parsed_values:
                    continue
                entity = self.registry.entities.get(getattr(previous.confirmed, slot) or "")
                if entity is None:
                    unresolved = previous.provisional.get(slot, "")
                    city = self.registry.resolve(unresolved, stage="exact").selected
                    entity = self.registry.entities.get(city or "")
                if entity:
                    parsed_values[slot] = "city:" + entity.city
            recognized = "search_trains" if explicit_mode == "rail" else "search_flights"
            update = False
            pending_slot = confirmed_candidate = exact_reply = None
        state.turn_id, state.generation_id, state.previous_turns = turn.turn_id, turn.generation_id, previous_turns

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
                value = pending_entity_value(turn.transcript)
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

        if (update and not parsed_values and not parsed.issues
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
                    state.evidence[key] = parsed.evidence.get(key, turn.transcript)
                continue
            started = perf_counter_ns()
            if stage_clock is not None:
                stage_clock[f"entity_{key}_start"] = monotonic_ns()
            other = "origin" if key == "destination" else "destination"
            context_id = confirmed.get(key)
            context = self.registry.entities.get(context_id)
            result = self.registry.resolve(value, kind=kind, city=context.city if context else None,
                                           exclude=confirmed.get(other))
            resolution_ms += (perf_counter_ns() - started) / 1e6
            if stage_clock is not None:
                stage_clock[f"entity_{key}_complete"] = monotonic_ns()
            candidates[key] = [asdict(candidate) for candidate in result.candidates]
            identifier = result.selected
            if identifier and kind and self.registry.entities[identifier].kind == "city":
                city = self.registry.entities[identifier].city
                known = self.registry.locations(city, kind)
                # Select a primary location only when the registry has one choice.
                if context and context.city == city and context.kind == kind:
                    identifier = context.id
                elif len(known) == 1:
                    identifier = known[0].id
                else:
                    identifier = None
                    confirmed.pop(key, None)
                    state.ambiguous_entities[key] = [entity.id for entity in known]
                    state.pending_issues[key] = f"Which {kind} in {self.registry.entities[result.selected].name}?"
            if identifier:
                confirmed[key] = identifier
                state.provisional.pop(key, None)
                state.ambiguous_entities.pop(key, None)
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
        if state.intent in ROUTE_INTENTS and (
            state.mode != previous.mode or state.confirmed != previous.confirmed or parsed.issues
            or any(key in state.pending_issues for key in ENTITY_SLOT)
        ):
            state.active_search_generation_id = None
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
        if parsed_values and all(key in parsed_values and key not in state.pending_issues
                                 for key in state.incomplete_fields):
            state.pending_issues.pop("transcript", None)
            state.incomplete_fields.clear()
        clarification = None
        if not state.intent or state.intent == "general_travel_query":
            clarification = Clarification(slot="intent", question=QUESTIONS["intent"])
        elif state.pending_issues:
            key, question = next(iter(state.pending_issues.items()))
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
        pending = self.state.pending_clarification
        date_slot = pending.slot if pending and pending.slot in ("travel_date", "return_date") else None
        established = (getattr(self.state.confirmed, date_slot) if date_slot else None) or self.state.confirmed.travel_date
        month = date_month_hint(self.state.provisional.get(date_slot, "")) if date_slot else None
        parsed = await asyncio.to_thread(extract, turn.transcript, self.registry, now, turn.repairs,
                                         established_date=established, established_month=month, pending_date=date_slot)
        parse_ms = (perf_counter_ns()-started)/1e6
        stage_clock["extraction_complete"] = monotonic_ns()
        if not current():
            return None
        started = perf_counter_ns()
        stage_clock["dialogue_start"] = monotonic_ns()
        state, candidates, clarification, entity_ms = await asyncio.to_thread(self.apply, turn, parsed, now, stage_clock)
        stage_clock["dialogue_complete"] = monotonic_ns()
        if (not current() or turn.turn_id <= self.state.turn_id
                or turn.generation_id <= self.state.generation_id):
            return None
        dialogue_ms = (perf_counter_ns()-started)/1e6 - entity_ms
        state.pending_clarification = clarification
        self.state = state
        self.result = None
        request = result = error = None
        tool_ms = 0.0
        tool = INTENT_TO_TOOL.get(state.intent)
        if tool and not clarification and parsed.intent.confidence != "unrelated":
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
        state.pending_clarification = clarification
        slots = state.confirmed.model_copy(deep=True)
        self.result = StructuredResult(
            session_id=state.session_id, turn_id=turn.turn_id, generation_id=turn.generation_id,
            committed_transcript=turn.transcript, reference_time=now,
            intent=parsed.intent, effective_intent=state.intent,
            extraction=parsed, validated_slots=slots, entity_candidates=candidates,
            canonical_entities={key: getattr(slots, key) for key in ENTITY_SLOT if getattr(slots, key)},
            dialogue_state=state.model_copy(deep=True), clarification=clarification,
            tool_arguments=request, tool_result=result, error=error, stage_clock_ns=stage_clock,
            latency_ms={"extraction": parse_ms, "entity_resolution": entity_ms, "dialogue": max(0, dialogue_ms),
                        "tool": tool_ms},
        )
        return self.result


class LiveTravel:
    """Phase 4 callback adapter. One cancellable job per room."""

    def __init__(self, on_result=None, *, phonetic=False, speculate=False, provider_factory=None):
        self.registry = Registry(phonetic=phonetic)
        self.on_result = on_result
        self.provider = provider_factory(self.registry) if provider_factory else None
        self.dispatcher = Dispatcher(self.provider, timeout=7, registry=self.registry) if self.provider else None
        self.dialogues = {}
        self.tasks = {}
        self.response_handlers = {}
        self.speculate = speculate
        self.drafts = {}
        self.emitters = {}

    def open(self, room, on_result=None, emit=None):
        self.dialogues[room] = TravelDialogue(room, self.registry, self.dispatcher)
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
            try:
                return await dialogue.consume(turn, current, draft=draft)
            finally:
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
        entities = {slot: self.registry.entities.get(getattr(slots, slot)) for slot in ENTITY_SLOT}
        data["journey_cities"] = {}
        for slot, entity in entities.items():
            if not entity:
                selected = self.registry.resolve(state.provisional.get(slot, ""), stage="exact").selected
                entity = self.registry.entities.get(selected or "")
            if entity:
                city = self.registry.entities.get("city:" + entity.city)
                data["journey_cities"][slot] = city.name if city else entity.name
        data["canonical_names"] = {slot: entity.name for slot, entity in entities.items() if entity}
        return data
