"""A room-local, optional speculative read-only search lease."""

import asyncio
from hashlib import sha256
from time import monotonic_ns
from types import SimpleNamespace

from pydantic import ValidationError

from .parsing import extract
from .registry import normalize
from .tools import INTENT_TO_TOOL, Request

SEARCHES = frozenset(("search_trains", "search_flights"))


def request_for(state):
    tool = INTENT_TO_TOOL.get(state.intent)
    if not tool:
        return None
    values = state.confirmed.model_dump(exclude_none=True, exclude={"currency"})
    if tool not in ("search_trains", "search_flights", "compare_fares"):
        relevant = {"get_pnr_status": "pnr", "calculate_refund": "pnr",
                    "get_train_running_status": "train_number"}.get(tool)
        values = {relevant: values[relevant]} if relevant in values else {}
    return Request(tool=tool, mode=state.mode, **values)


def fingerprint(request):
    return sha256(request.model_dump_json().encode()).digest()


class SearchDraft:
    def __init__(self, dialogue, generation, raw, reference, current, emit):
        self.generation, self.text = generation, normalize(raw)
        self.current, self.emit = current, emit
        self.key = None
        self.started_ns = None
        self.outcome = None
        previous = dialogue.state.model_copy(deep=True)
        self.task = asyncio.create_task(self.prepare(dialogue, previous, raw, reference))
        self.task.add_done_callback(self.inspect_failure)

    def inspect_failure(self, task):
        if not task.cancelled() and task.exception() is not None:
            self.note("draft_error")

    def note(self, reason):
        if self.outcome is None:
            self.outcome = reason
            age_ms = (monotonic_ns()-self.started_ns)/1e6 if self.started_ns else None
            self.emit("travel_speculation_outcome", generation_id=self.generation, outcome=reason,
                      issued=self.started_ns is not None, issue_age_ms=age_ms)

    def discard(self, reason):
        self.note(reason)
        if not self.task.done():
            self.task.cancel()

    async def prepare(self, dialogue, previous, raw, reference):
        def plan():
            parsed = extract(raw, dialogue.registry, reference)
            # Explicit searches only. Turn repairs, confirmations, preference
            # changes and other intents still use the committed path.
            if parsed.intent.name not in SEARCHES or parsed.reset:
                return None
            turn = SimpleNamespace(session_id=previous.session_id, transcript=raw,
                                   generation_id=self.generation, turn_id=previous.turn_id+1)
            state, _, clarification, _ = dialogue.apply(turn, parsed, reference, previous=previous)
            if clarification:
                return None
            try:
                request = request_for(state)
                return request if request and request.tool in SEARCHES else None
            except ValidationError:
                return None

        request = await asyncio.to_thread(plan)
        if not request or not self.current() or self.outcome is not None:
            self.note("ineligible")
            return None
        self.key = fingerprint(request)
        self.started_ns = monotonic_ns()
        self.emit("travel_speculation_issued", generation_id=self.generation)
        return await dialogue.dispatcher.run(request, reference, self.current)

    async def for_final(self, request, generation, reference, current):
        if self.outcome is not None:
            return None
        if not current() or not self.current() or generation != self.generation:
            self.discard("stale_generation")
            return None
        if self.key is None:
            self.discard("not_ready")
            return None
        if fingerprint(request) != self.key:
            self.discard("fingerprint_mismatch")
            return None
        try:
            result = await self.task
        except Exception:
            self.note("draft_error")
            return None
        if not current() or self.outcome is not None:
            self.note("stale_generation")
            return None
        if not result or result.error or not result.offers or any(offer.expires_at <= reference for offer in result.offers):
            self.note("draft_failure_or_expiry")
            return None
        self.note("hit")
        return result
