"""Sample-clock conversational policy. No transport, provider or playback dependencies."""

from collections import deque
from dataclasses import asdict, dataclass
from enum import StrEnum

from .normalize import normalize

SAMPLES_PER_MS = 16
FIXED_MS = (200, 400, 600, 800)
FINAL_GRACE_MS = 320
FILLERS = {"um", "umm", "uh", "hmm", "erm", "अं", "उम्"}
UNFINISHED = {
    "to", "from", "and", "but", "for", "because", "with", "at", "se", "ko", "ke",
    "aur", "lekin", "से", "को", "के", "और", "लेकिन", "तक",
}
REPAIRS = (
    ("arey", "nahi"), ("अरे", "नहीं"), ("i", "mean"), ("actually",), ("sorry",),
    ("no",), ("nahi",), ("matlab",), ("नहीं",), ("मतलब",), ("सॉरी",), ("एक्चुअली",),
)
HESITATIONS = FILLERS | {"actually", "sorry", "matlab", "मतलब", "nahi", "नहीं"}


class State(StrEnum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    USER_SPEAKING = "USER_SPEAKING"
    POSSIBLE_END = "POSSIBLE_END"
    TURN_COMMITTED = "TURN_COMMITTED"
    AGENT_SPEAKING = "AGENT_SPEAKING"
    INTERRUPTED = "INTERRUPTED"


@dataclass(frozen=True, slots=True)
class TurnSettings:
    mode: str = "adaptive"
    fixed_ms: int = 600
    timeout_ms: int = 1800
    interrupt_ms: int = 160
    interrupt_probability: float = .75
    recover_transcript: bool = False

    def __post_init__(self):
        if (self.mode not in ("fixed", "adaptive", "smart-turn") or self.fixed_ms not in FIXED_MS
                or not 900 <= self.timeout_ms <= 5000 or not 64 <= self.interrupt_ms <= 1000
                or not .5 <= self.interrupt_probability <= 1):
            raise ValueError("Invalid turn settings")


@dataclass(frozen=True, slots=True)
class Decision:
    action: str
    reason: str
    sample: int
    delay_ms: float


@dataclass(frozen=True, slots=True)
class Repair:
    marker: str
    token_index: int
    source: str


@dataclass(frozen=True, slots=True)
class CommittedTurn:
    session_id: str
    track_id: str
    turn_id: int
    generation_id: int
    transcript: str
    raw_history: tuple
    finalized_segments: tuple
    speech_start_sample: int
    speech_end_sample: int
    decision_sample: int
    sample_rate: int
    confidence: float | None
    repairs: tuple[Repair, ...]
    used_partial: bool
    reason: str
    history_truncated: bool


@dataclass(frozen=True, slots=True)
class Interruption:
    session_id: str
    track_id: str
    generation_id: int
    speech_start_sample: int
    decision_sample: int
    confirmation_ms: float


class TranscriptAccumulator:
    def __init__(self):
        self.history = deque(maxlen=128)
        self.finals = deque(maxlen=64)
        self.partial = None
        self.revision_sample = self.transcript_sample = None
        self.truncated = False

    def add(self, event, sample):
        self.transcript_sample = sample
        if event.kind == "partial":
            repeated = self.partial and normalize(event.raw) == normalize(self.partial.raw)
            if self.finals:
                final = self.finals[-1]
                if event.end_sample is not None and final.end_sample is not None and event.end_sample <= final.end_sample:
                    return
            if not repeated:
                self.revision_sample = sample
            self.partial = event
        else:
            self.truncated |= len(self.finals) == self.finals.maxlen
            self.finals.append(event)
            if (not self.partial or event.end_sample is None or self.partial.end_sample is None
                    or self.partial.end_sample <= event.end_sample):
                self.partial = self.revision_sample = None
        self.truncated |= len(self.history) == self.history.maxlen
        self.history.append(event)

    def text(self):
        segments = [event.raw for event in self.finals]
        if self.partial:
            # Some providers issue interim text which includes the finalized prefix.
            prefix = normalize(" ".join(segments))
            interim = normalize(self.partial.raw)
            if not prefix or (interim != prefix and not interim.startswith(prefix + " ")):
                segments.append(self.partial.raw)
            elif interim.startswith(prefix + " "):
                return self.partial.raw
        return " ".join(segments).strip()

    @staticmethod
    def repairs(text, source):
        tokens = normalize(text).casefold().split()
        found = []
        index = 0
        while index < len(tokens):
            for marker in REPAIRS:
                end = index + len(marker)
                if index > 0 and end < len(tokens) and tuple(tokens[index:end]) == marker:
                    found.append(Repair(" ".join(marker), index, source))
                    index = end - 1
                    break
            index += 1
        return tuple(found)


class TurnManager:
    def __init__(self, session_id, settings, emit, on_commit=None, on_interrupt=None):
        self.session_id, self.settings, self.emit = session_id, settings, emit
        self.on_commit, self.on_interrupt = on_commit, on_interrupt
        self.generation = self.turn_id = 0
        self.track = None
        self.state = State.IDLE
        self.committed = self.interruption = None
        self.reset_clock()

    def reset_clock(self):
        self.sample = self.floor = 0
        self.probability = self.prediction = None
        self.last_decision = None
        self.stable_revision = None
        self.candidate = self.start = self.end = self.resume_sample = None
        self.voiced_samples = 0
        self.transcript = TranscriptAccumulator()
        self.staged = deque(maxlen=16)
        self.final_keys = deque(maxlen=128)

    def attach(self, track):
        if self.track == track:
            return
        self.detach(self.track)
        self.track = track
        self.state = State.LISTENING

    def detach(self, track):
        if track is None or track != self.track:
            return
        self.generation += 1
        self.track = None
        self.state = State.IDLE
        self.reset_clock()
        self.committed = self.interruption = None

    def is_current(self, generation):
        return self.track is not None and generation == self.generation

    def start_playback(self, generation):
        if not self.is_current(generation) or self.state != State.TURN_COMMITTED or self.candidate is not None:
            return False
        self.state = State.AGENT_SPEAKING
        return True

    def playback_finished(self, generation):
        if generation == self.generation and self.state == State.AGENT_SPEAKING:
            self.candidate = None
            self.state = State.LISTENING

    def accept(self, track, event):
        if self.track != track or event.kind not in ("partial", "final") or not event.raw.strip():
            return
        if event.end_sample is not None and event.end_sample <= self.floor:
            self.emit("turn_transcript_late", end_sample=event.end_sample, floor_sample=self.floor)
            return
        if event.kind == "final":
            keys = []
            if event.event_id is not None:
                keys.append(("id", event.connection_id, event.event_id))
            if event.end_sample is not None:
                keys.append((event.start_sample, event.end_sample, normalize(event.raw)))
            if any(key in self.final_keys for key in keys):
                return
            if not keys and self.transcript.finals and self.transcript.finals[-1].raw == event.raw:
                return
            self.final_keys.extend(keys)
        if self.start is None:
            if self.floor == 0 or event.end_sample is not None or self.candidate is not None:
                self.staged.append((self.sample, event))
            return
        if event.end_sample is not None and event.end_sample + 512 < self.start:
            return
        if self.floor and event.end_sample is None and event.kind == "final" and not self.transcript.partial:
            self.emit("turn_transcript_unattributed", sample=self.sample)
            return
        self.transcript.add(event, self.sample)
        if self.state == State.POSSIBLE_END:
            self.decide()

    def begin(self, onset, interrupted):
        self.generation += 1
        self.turn_id += 1
        self.start, self.end = onset, self.sample
        self.resume_sample = self.prediction = None
        self.voiced_samples = self.sample - onset
        self.state = State.USER_SPEAKING
        self.last_decision = None
        self.transcript = TranscriptAccumulator()
        for arrived, event in self.staged:
            if (event.end_sample is not None and event.end_sample > onset
                    or event.end_sample is None and arrived >= max(self.floor, onset - 1024)):
                self.transcript.add(event, self.sample)
        self.staged.clear()
        self.candidate = None
        self.emit("turn_speech_start", turn_id=self.turn_id, sample=onset, interrupted=interrupted)

    def observe(self, track, window):
        if track != self.track or window.end_sample <= self.sample:
            return
        previous = self.sample
        self.sample, self.probability = window.end_sample, window.value
        if window.start_sample != previous:
            self.candidate = None
            if self.start is not None:
                self.emit("turn_audio_gap", expected_sample=previous, start_sample=window.start_sample)
                self.resume_sample = window.start_sample
        playback = self.state == State.AGENT_SPEAKING
        threshold = self.settings.interrupt_probability if playback else (.35 if self.start is not None else .5)
        if window.value >= threshold:
            if self.start is not None:
                if window.start_sample - self.end >= 128 * SAMPLES_PER_MS:
                    self.resume_sample = window.start_sample
                self.voiced_samples += window.end_sample - window.start_sample
                self.end = self.sample
                self.state = State.USER_SPEAKING
                return
            if self.candidate is None:
                self.candidate = window.start_sample
                if playback:
                    self.emit("turn_interruption_candidate", generation_id=self.generation, sample=self.candidate)
            duration_ms = (self.sample - self.candidate) / SAMPLES_PER_MS
            if duration_ms >= (self.settings.interrupt_ms if playback else 64):
                onset = self.candidate
                old_generation = self.generation
                self.begin(onset, playback)
                if playback:
                    self.state = State.INTERRUPTED
                    self.interruption = Interruption(self.session_id, track, old_generation, onset, self.sample, duration_ms)
                    self.emit("turn_interrupted", generation_id=old_generation, sample=self.sample,
                              onset_sample=onset, confirmation_ms=duration_ms)
                    if self.on_interrupt:
                        self.on_interrupt(self.interruption)
                    self.state = State.USER_SPEAKING
            return
        self.candidate = None
        if self.start is not None:
            if self.state == State.USER_SPEAKING:
                self.emit("turn_vad_speech_end", generation_id=self.generation,
                          sample=self.sample, speech_end_sample=self.end)
            self.state = State.POSSIBLE_END
            self.decide()

    def take_stable_partial(self):
        revision = self.transcript.revision_sample
        key = (self.generation, revision)
        if (self.start is None or self.transcript.partial is None or revision is None
                or self.sample - revision < 3200 or key == self.stable_revision):
            return None
        self.stable_revision = key
        self.emit("turn_stable_partial", generation_id=self.generation, sample=self.sample,
                  revision_sample=revision, speech_end_candidate_sample=self.end)
        return self.transcript.partial.raw

    def prediction_is_current(self, track, anchor):
        return (self.track == track and self.state == State.POSSIBLE_END
                and anchor == (self.generation, self.end))

    def set_prediction(self, track, anchor, probability):
        if self.prediction_is_current(track, anchor):
            self.prediction = (anchor, probability)
            self.decide()

    def decide(self):
        silence = (self.sample - self.end) / SAMPLES_PER_MS
        text = self.transcript.text()
        tokens = normalize(text).casefold().split()
        revision = self.transcript.revision_sample
        pending_partial = self.transcript.partial is not None
        last_final = self.transcript.finals[-1] if self.transcript.finals else None
        incomplete_segment = self.resume_sample is not None and (
            not last_final
            or last_final.end_sample is not None and last_final.end_sample <= self.resume_sample
            or (self.transcript.transcript_sample or 0) < self.resume_sample
        )
        hold_ms = self.settings.fixed_ms
        reason = "fixed_silence"
        if self.settings.mode != "fixed":
            if not tokens or all(token in FILLERS for token in tokens):
                hold_ms, reason = 1100, "filler_or_no_text"
            elif tokens[-1] in UNFINISHED or tokens[-1] in HESITATIONS:
                hold_ms, reason = 1100, "unfinished_construction"
            elif self.probability >= .20:
                hold_ms, reason = 480, "residual_speech_probability"
            elif self.voiced_samples < 250 * SAMPLES_PER_MS:
                hold_ms, reason = 384, "short_speech"
            else:
                hold_ms, reason = 288, "complete_transcript"
        # Some provider finals end mid-route even though they carry a final flag.
        # Allow later segments until the existing deadline, then request a repeat.
        incomplete_route = self.settings.recover_transcript and pending_partial is False and bool(tokens) and (
            tokens[-1] in {"to", "from", "se", "से", "तक"} and len(tokens) >= 3
        )
        deadline_ms = self.settings.timeout_ms
        if self.settings.recover_transcript and (pending_partial or incomplete_segment):
            deadline_ms += FINAL_GRACE_MS
        if silence >= self.settings.timeout_ms and silence < deadline_ms:
            self.report("HOLD", "awaiting_final_grace")
            return
        if silence >= deadline_ms:
            if tokens and not all(token in FILLERS for token in tokens):
                reason = "timeout_without_resumed_segment" if incomplete_segment else (
                    "incomplete_transcript" if incomplete_route else "transcript_timeout")
                self.commit(text, reason)
            elif self.settings.recover_transcript and self.voiced_samples >= 256 * SAMPLES_PER_MS:
                self.commit("", "missing_transcript")
            else:
                self.report("HOLD", "timeout_without_usable_transcript")
                self.retire()
            return
        if self.settings.mode == "smart-turn":
            prediction = self.prediction if self.prediction and self.prediction[0] == (self.generation, self.end) else None
            if prediction is None:
                self.report("HOLD", "awaiting_acoustic_prediction")
                return
            if prediction[1] is None:
                reason = "adaptive_model_fallback"
            elif prediction[1] <= .5:
                self.report("HOLD", "acoustic_model_continue")
                return
            else:
                hold_ms, reason = 256, "acoustic_model_complete"
        if silence < hold_ms:
            self.report("HOLD", reason)
        elif not tokens:
            self.report("HOLD", "awaiting_transcript")
        elif revision is not None and (self.sample - revision) < 128 * SAMPLES_PER_MS:
            self.report("HOLD", "recent_asr_revision")
        elif incomplete_segment:
            self.report("HOLD", "awaiting_resumed_segment")
        elif pending_partial:
            self.report("HOLD", "awaiting_provider_final")
        elif incomplete_route:
            self.report("HOLD", "awaiting_complete_route")
        else:
            self.commit(text, reason)

    def report(self, action, reason):
        if self.last_decision and (action, reason) == (self.last_decision.action, self.last_decision.reason):
            return
        delay = (self.sample - self.end) / SAMPLES_PER_MS
        self.last_decision = Decision(action, reason, self.sample, delay)
        self.emit("turn_decision", turn_id=self.turn_id, generation_id=self.generation, action=action,
                  reason=reason, sample=self.sample, speech_end_sample=self.end, delay_ms=delay)

    def retire(self):
        self.floor = self.sample
        self.start = self.end = self.resume_sample = None
        self.transcript = TranscriptAccumulator()
        self.state = State.LISTENING

    def submit_text(self, text, reason="text_input"):
        """Inject a committed typed turn into the normal dialogue pipeline.

        This bypasses ASR and speech evidence only; intent, slots, canonical
        entities, tools, dialogue state and response generation are unchanged.
        """
        if not isinstance(text, str) or not text.strip():
            return None
        if len(text) > 2000:
            raise ValueError("Text turn is too long")
        if self.track is None:
            self.attach("text-input")
        # Supersede any in-flight spoken generation with the explicit typed turn.
        self.generation += 1
        self.turn_id += 1
        self.start = self.end = self.sample
        self.resume_sample = self.prediction = None
        self.candidate = None
        generation = self.generation
        turn = CommittedTurn(
            session_id=self.session_id,
            track_id=self.track,
            turn_id=self.turn_id,
            generation_id=generation,
            transcript=text.strip(),
            raw_history=(),
            finalized_segments=(),
            speech_start_sample=self.sample,
            speech_end_sample=self.sample,
            decision_sample=self.sample,
            sample_rate=16000,
            confidence=None,
            repairs=TranscriptAccumulator.repairs(text, "committed"),
            used_partial=False,
            reason=reason,
            history_truncated=False,
        )
        self.retire()
        self.staged.clear()
        self.state = State.TURN_COMMITTED
        self.committed = turn
        self.emit("turn_committed", turn_id=turn.turn_id, generation_id=generation,
                  used_partial=False, repairs=0, history_truncated=False, source="text_input")
        if self.on_commit:
            self.on_commit(turn)
        return turn

    def commit(self, text, reason):
        self.report("EOT", reason)
        partial = self.transcript.partial is not None
        finals = tuple(self.transcript.finals)
        confidence = [event.confidence for event in finals if event.confidence is not None]
        result = CommittedTurn(
            self.session_id, self.track, self.turn_id, self.generation, text, tuple(self.transcript.history), finals,
            self.start, self.end, self.sample, 16000, min(confidence) if confidence and not partial else None,
            self.transcript.repairs(text, "committed"), partial, reason, self.transcript.truncated,
        )
        self.retire()
        self.committed = result
        self.state = State.TURN_COMMITTED
        self.emit("turn_committed", turn_id=result.turn_id, generation_id=result.generation_id,
                  used_partial=partial, repairs=len(result.repairs), history_truncated=result.history_truncated)
        if self.on_commit:
            self.on_commit(result)

    def snapshot(self):
        text = self.transcript.text()
        committed = self.committed
        latest = None if not committed else dict(
            turn_id=committed.turn_id, generation_id=committed.generation_id,
            transcript=committed.transcript, repairs=[asdict(repair) for repair in committed.repairs],
            used_partial=committed.used_partial,
        )
        return dict(state=self.state, mode=self.settings.mode, fixed_ms=self.settings.fixed_ms,
                    probability=self.probability, acoustic_probability=self.prediction[1] if self.prediction else None, generation_id=self.generation,
                    decision=asdict(self.last_decision) if self.last_decision else None,
                    committed=latest,
                    interruption=asdict(self.interruption) if self.interruption else None,
                    repairs=[asdict(repair) for repair in self.transcript.repairs(text, "provisional")])
