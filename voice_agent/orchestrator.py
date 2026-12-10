"""Room-local response planning, dialogue language and diagnostic history."""

from collections import deque
from time import monotonic
import re

from .providers import ProviderError
from .render import GroundedRenderer, select_language


class VoiceAgent:
    def __init__(self, registry, synthesizer, planner=None, default_language="en", *, concise=False):
        self.renderer = GroundedRenderer(registry)
        self.concise = concise
        self.tts, self.planner = synthesizer, planner
        self.language = default_language
        self.explicit = None
        self.history = deque(maxlen=12)
        self.status = "listening"

    def remember(self, result):
        record = {
            "turn_id": result.turn_id, "generation_id": result.generation_id,
            "user": result.committed_transcript, "agent": None, "status": "thinking", "latency_ms": {},
        }
        tool = result.tool_result
        if tool and self.concise:
            record["source_metadata"] = tool.source.model_dump(mode="json") if tool.source else {"data_type": "simulated"}
        self.history.append(record)
        self.status = "thinking"
        return record

    def snapshot(self):
        return {"language": self.language, "state": self.status, "history": list(self.history)}

    async def prepare(self, result, current, record, emit, metadata=()):
        if not current():
            return None
        start = monotonic()
        language, preference = select_language(result.committed_transcript, self.language, self.explicit, metadata)
        topic = None
        fallback = False
        general = (result.effective_intent == "general_travel_query" and not result.tool_result
                   and not result.error and (not result.clarification or result.clarification.slot == "intent"))
        if not preference and general and self.planner:
            llm_started = monotonic()
            emit("voice_llm_request")
            try:
                question = re.sub(r"\b[0-9][0-9 .+-]{4,}[0-9]\b|[^\s@]+@[^\s@]+", "[redacted]", result.committed_transcript)
                plan = await self.planner.plan(question)
                topic = plan.plan.topic
                record["latency_ms"]["llm"] = plan.duration_ms
                if plan.first_token_ms is not None:
                    record["latency_ms"]["llm_first_token"] = plan.first_token_ms
                emit("voice_llm_complete", first_token_ms=plan.first_token_ms, duration_ms=plan.duration_ms,
                     usage=plan.usage)
            except (ProviderError, TimeoutError) as error:
                fallback = True
                emit("voice_llm_fallback", reason=str(error) if isinstance(error, ProviderError) else "timeout",
                     duration_ms=(monotonic()-llm_started)*1000)
        if not current():
            return None
        self.language = language
        if preference:
            self.explicit = language
        acknowledge = preference and not result.tool_result and not result.error and (
            not result.clarification or result.clarification.slot == "intent")
        reply = self.renderer.render(result, language, topic=topic, preference=acknowledge, fallback=fallback, concise=self.concise)
        record.update(agent=reply.display_text, language=language, kind=reply.kind)
        tool = result.tool_result
        if self.concise and tool and reply.kind in ("grounded", "live_provider"):
            rows = tool.cards if not tool.simulated else tool.offers
            record["structured_cards"] = [row.model_dump(mode="json") for row in rows]
        if result.comparison_results:
            record["comparison_groups"] = [
                {"mode": mode, "source": item.source.model_dump(mode="json") if item.source else {"data_type": "simulated"},
                 "cards": [card.model_dump(mode="json") for card in (item.offers if item.simulated else item.cards)]}
                for mode, item in result.comparison_results.items() if not item.error and (item.cards or item.offers)
            ]
        record["latency_ms"]["response_text"] = (monotonic()-start)*1000
        emit("voice_text_ready", language=language, kind=reply.kind, characters=sum(map(len, reply.speech)),
             duration_ms=record["latency_ms"]["response_text"])
        return reply
