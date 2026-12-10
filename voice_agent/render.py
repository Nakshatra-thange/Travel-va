"""Deterministic response grounding and value-specific speech rendering."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from travel_intelligence.tools import CancellationPolicy, PNRStatus, RefundQuote, RunningStatus
from .providers import Language

EN = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
      "fifteen sixteen seventeen eighteen nineteen").split()
TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
HI = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस "
    "बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस "
    "चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस "
    "छियालीस सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन "
    "उनसठ साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर "
    "चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी "
    "सत्तासी अट्ठासी नवासी नब्बे इक्यानवे बानवे तिरानवे चौरानवे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()
EN_MONTHS = "January February March April May June July August September October November December".split()
HI_MONTHS = "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split()
LANGUAGE_NAMES = {"en": "English", "hi": "हिंदी", "hinglish": "Hinglish"}


def select_language(text, previous="en", explicit=None, metadata=()):
    words = text.casefold()
    preference = re.search(r"\b(?:speak|reply|answer|respond|switch)\s+(?:to\s+|in\s+)?(english|hindi|hinglish)\b"
                           r"|\b(hindi|hinglish|english)\s+(?:mein|me)\s+(?:bolo|boliye|batao)\b"
                           r"|(हिंदी|हिन्दी|अंग्रेज़ी|अंग्रेजी) में (?:बोलो|बताओ|बताइए|बोलिए)", words)
    if preference:
        value = next(value for value in preference.groups() if value)
        return ({"english": "en", "hindi": "hi", "hinglish": "hinglish",
                 "हिंदी": "hi", "हिन्दी": "hi", "अंग्रेज़ी": "en", "अंग्रेजी": "en"}[value], True)
    if explicit:
        return explicit, False
    if re.search(r"\b(?:mujhe|chahiye|kal|jaana|jana|batao|nahi|saadhe|yaar|aap|kaunsi|kaunsa)\b", words):
        return "hinglish", False
    native = len(re.findall(r"[\u0900-\u097f]+", words))
    latin = len(re.findall(r"[a-z]+", words))
    if native and latin >= 4:
        return "hinglish", False
    if native >= 2:
        return "hi", False
    if latin >= 4:
        return "en", False
    if native and any(lang and lang.lower().startswith("hi") for lang in metadata):
        return "hi", False
    return previous, False


def pick(language, en, hi, hinglish):
    return (en, hi, hinglish)[("en", "hi", "hinglish").index(language)]


def number(n, language):
    if n < 0:
        return pick(language, "minus ", "माइनस ", "minus ") + number(-n, language)
    hindi = language != "en"
    if n < (100 if hindi else 20):
        return (HI if hindi else EN)[n]
    if n < 100:
        return TENS[n//10] + (f" {EN[n%10]}" if n%10 else "")
    scales = ((10000000, "करोड़"), (100000, "लाख"), (1000, "हज़ार"), (100, "सौ")) if hindi else (
        (1000000000, "billion"), (1000000, "million"), (1000, "thousand"), (100, "hundred"))
    for size, name in scales:
        if n >= size:
            rest = n % size
            return f"{number(n//size, language)} {name}" + (f" {number(rest, language)}" if rest else "")
    raise AssertionError(n)


def money(paise, language, spoken):
    rupees, coins = divmod(paise, 100)
    if not spoken:
        return f"INR {rupees:,}" + (f".{coins:02}" if coins else "")
    text = f"{number(rupees, language)} {pick(language, 'rupees', 'रुपये', 'रुपये')}"
    if coins:
        text += f" {pick(language, 'and', 'और', 'और')} {number(coins, language)} {pick(language, 'paise', 'पैसे', 'पैसे')}"
    return text


def clock(value, language, spoken):
    if not spoken:
        return value.strftime("%H:%M")
    hour, minute = value.hour, value.minute
    display = number(hour % 12 or 12, language)
    if minute:
        if language == "en" and minute < 10:
            display += " oh"
        display += f" {number(minute, language)}"
    if language == "en":
        if minute == 0 and hour in (0, 12):
            return "midnight" if hour == 0 else "noon"
        return f"{display} in the " + ("morning" if hour < 12 else "afternoon" if hour < 17 else "evening" if hour < 22 else "night")
    return ("सुबह" if hour < 12 else "दोपहर" if hour < 17 else "शाम" if hour < 22 else "रात") + f" {display} बजे"


def day(value, language, spoken):
    if not spoken:
        return value.date().isoformat()
    return f"{number(value.day, language)} {(EN_MONTHS if language == 'en' else HI_MONTHS)[value.month-1]} {number(value.year, language)}"


def code(value, language, spoken):
    if not spoken:
        return value
    return " ".join(number(int(c), language) if c in "0123456789" else c for c in value)


@dataclass(frozen=True)
class Reply:
    session_id: str
    turn_id: int
    generation_id: int
    language: Language
    display: str
    speech: tuple[str, ...]
    kind: str

    @property
    def display_text(self):
        return self.display

    @property
    def spoken_text(self):
        return " ".join(self.speech)


TOPICS = {
    "baggage": ("Check your carrier's baggage allowance for your route and fare.",
                "अपने मार्ग और किराये के लिए बैगेज नियम अपने कैरियर से जाँचें।",
                "Apne route aur fare ke baggage rules carrier se check kar lijiye."),
    "documents": ("Check the carrier and destination's official document requirements before travel.",
                  "यात्रा से पहले कैरियर और गंतव्य की आधिकारिक दस्तावेज़ आवश्यकताएँ जाँचें।",
                  "Travel se pehle carrier aur destination ke official document rules check kar lijiye."),
    "connections": ("Check the transfer requirements with your carrier before choosing a connection.",
                    "कनेक्शन चुनने से पहले ट्रांसफ़र की आवश्यकताएँ कैरियर से जाँचें।",
                    "Connection choose karne se pehle transfer rules carrier se check kar lijiye."),
    "support": ("I can look up flights and trains. Where would you like to travel?",
                "मैं उड़ानें और ट्रेनें खोज सकता हूँ। आप कहाँ जाना चाहेंगे?",
                "Main flights aur trains dhoond sakta hoon. Aap kahan jaana chahenge?"),
}
CLARIFY = {
    "origin": ("Where are you leaving from?", "आप कहाँ से निकलेंगे?", "Aap kahan se niklenge?"),
    "destination": ("Where would you like to go?", "आप कहाँ जाना चाहेंगे?", "Aap kahan jaana chahenge?"),
    "travel_date": ("What date would you like to travel?", "आप किस तारीख़ को जाना चाहेंगे?", "Aap kis tareekh ko travel karenge?"),
    "return_date": ("What is your return date?", "वापसी की तारीख़ क्या है?", "Return ki tareekh kya hai?"),
    "departure_time": ("What departure time should I use?", "निकलने का समय क्या है?", "Departure ka time kya hai?"),
    "arrival_time": ("What arrival time should I use?", "पहुँचने का समय क्या है?", "Arrival ka time kya hai?"),
    "passengers": ("How many passengers are travelling?", "कितने यात्री हैं?", "Kitne passengers hain?"),
    "budget_paise": ("What is your budget in rupees?", "आपका बजट रुपये में कितना है?", "Rupees mein aapka budget kitna hai?"),
    "currency": ("What is your budget in rupees?", "आपका बजट रुपये में कितना है?", "Rupees mein aapka budget kitna hai?"),
    "pnr": ("What is your ten digit PNR?", "आपका दस अंकों का पी एन आर क्या है?", "Aapka das digit ka P N R kya hai?"),
    "train_number": ("What is the train number?", "ट्रेन का नंबर क्या है?", "Train number kya hai?"),
    "transcript": ("Could you repeat the complete request?", "कृपया पूरा अनुरोध फिर से कहें।", "Puri request dobara boliye."),
    "mode": ("Is this for a train or a flight?", "ट्रेन चाहिए या उड़ान?", "Train chahiye ya flight?"),
    "intent": ("Would you like to search for a train or a flight?", "आप ट्रेन ढूँढना चाहते हैं या उड़ान?",
               "Aap train search karna chahenge ya flight?"),
}
CLARIFY_MORE = {
    "origin": ("What is the exact origin city, airport or railway station name? You can spell it or type it.",
                "शुरुआती स्थान का सही शहर, हवाई अड्डा या रेलवे स्टेशन का नाम क्या है? आप स्पेलिंग बता सकते हैं या टाइप कर सकते हैं।",
                "Origin ka exact city, airport ya railway station ka naam kya hai? Aap spelling bata sakte hain ya type kar sakte hain."),
    "destination": ("What is the exact destination city, airport or railway station name? You can spell it or type it.",
                     "गंतव्य का सही शहर, हवाई अड्डा या रेलवे स्टेशन का नाम क्या है? आप स्पेलिंग बता सकते हैं या टाइप कर सकते हैं।",
                     "Destination ka exact city, airport ya railway station ka naam kya hai? Aap spelling bata sakte hain ya type kar sakte hain."),
}
CLARIFY_FINAL = {
    "origin": ("I still can't match the origin. Please type or spell the exact name, choose a shown candidate, or say 'start over' to restart. I won't guess a location.",
                "मैं शुरुआती स्थान नहीं पहचान पा रहा हूँ। सही नाम टाइप या स्पेल करें, दिखाया गया विकल्प चुनें, या नए सिरे से शुरू करने के लिए 'start over' कहें। मैं स्थान अनुमानित नहीं करूँगा।",
                "Main origin match nahi kar pa raha. Exact naam type/spell kijiye, shown candidate choose kijiye, ya restart ke liye 'start over' kahiye. Main location guess nahi karunga."),
    "destination": ("I still can't match the destination. Please type or spell the exact name, choose a shown candidate, or say 'start over' to restart. I won't guess a location.",
                     "मैं गंतव्य नहीं पहचान पा रहा हूँ। सही नाम टाइप या स्पेल करें, दिखाया गया विकल्प चुनें, या नए सिरे से शुरू करने के लिए 'start over' कहें। मैं स्थान अनुमानित नहीं करूँगा।",
                     "Main destination match nahi kar pa raha. Exact naam type/spell kijiye, shown candidate choose kijiye, ya restart ke liye 'start over' kahiye. Main location guess nahi karunga."),
}
CLARIFY_FINAL_GENERAL = (
    "I can't match that. Please type it exactly, choose a shown candidate, or say 'start over' to restart.",
    "मैं मिलान नहीं कर पा रहा हूँ। सही नाम टाइप करें, दिखाया गया विकल्प चुनें, या 'start over' कहें।",
    "Match nahi ho pa raha. Exact naam type kijiye, shown candidate choose kijiye, ya 'start over' kahiye.",
)


def clarification_prompt(slot, language, attempts=1, exhausted=False):
    if attempts >= 3 or exhausted:
        return pick(language, *CLARIFY_FINAL.get(slot, CLARIFY_FINAL_GENERAL))
    if attempts == 2 and slot in CLARIFY_MORE:
        return pick(language, *CLARIFY_MORE[slot])
    if attempts == 2:
        return pick(language, *CLARIFY.get(slot, CLARIFY["transcript"])) + " " + pick(
            language, "Please type it exactly.", "कृपया सही नाम टाइप करें।", "Please exact type kijiye.")
    return pick(language, *CLARIFY.get(slot, CLARIFY["transcript"]))


ERRORS = {
    "no_availability": ("I found no simulated offers that match. Could you change the date or budget?",
                        "कोई मेल खाता सिम्युलेटेड विकल्प नहीं मिला। तारीख़ या बजट बदलेंगे?",
                        "Matching simulated option nahi mila. Date ya budget badalenge?"),
    "invalid_pnr": CLARIFY["pnr"],
    "stale_quote": ("That simulated quote expired. Please ask for a new quote.",
                    "वह सिम्युलेटेड किराया समाप्त हो गया। नया किराया पूछें।",
                    "Woh simulated quote expire ho gaya. Naya quote maangiye."),
    "failure": ("I couldn't verify a simulated result. Please try again.",
                "सिम्युलेटेड परिणाम की पुष्टि नहीं हुई। कृपया फिर कोशिश करें।",
                "Simulated result verify nahi hua. Phir se try kijiye."),
}


def grounded(result):
    """Revalidate current arguments and result consistency before speaking facts."""
    request, tool = result.tool_arguments, result.tool_result
    if not request or not tool or not tool.simulated or request.tool != tool.tool or tool.error:
        return False
    if tool.offers:
        if not any(offer.leg == "outbound" for offer in tool.offers):
            return False
        if tool.tool not in ("search_flights", "search_trains", "compare_fares"):
            return False
        ids = {offer.id for offer in tool.offers}
        if len(ids) != len(tool.offers):
            return False
        by_id = {offer.id: offer for offer in tool.offers}
        for offer in tool.offers:
            outbound = offer.leg == "outbound"
            route = (request.origin, request.destination) if outbound else (request.destination, request.origin)
            expected_day = request.travel_date if outbound else request.return_date
            if ((offer.origin, offer.destination) != route or offer.departure.date() != expected_day
                    or not re.fullmatch(r"[A-Z]{2,3}[0-9]{1,4}|[0-9]{5}", offer.service_number)
                    or offer.fare_paise <= 0 or offer.arrival <= offer.departure or offer.passengers != request.passengers
                    or offer.duration_minutes * 60 != (offer.arrival - offer.departure).total_seconds()
                    or offer.seats_available < request.passengers or offer.expires_at <= result.reference_time
                    or offer.expires_at <= offer.quoted_at
                    or request.budget_paise and offer.fare_paise > request.budget_paise * (request.passengers if request.budget_per_person else 1)):
                return False
            if request.return_date and (not offer.paired_offer_ids or any(
                partner not in by_id or by_id[partner].leg == offer.leg
                or (request.budget_paise and offer.fare_paise + by_id[partner].fare_paise > request.budget_paise * (request.passengers if request.budget_per_person else 1))
                or (by_id[partner].departure < offer.arrival if outbound else offer.departure < by_id[partner].arrival)
                for partner in offer.paired_offer_ids
            )):
                return False
        return True
    detail = tool.detail
    if tool.tool == "calculate_refund":
        return (isinstance(detail, RefundQuote) and 0 <= detail.fee_paise <= detail.paid_paise
                and detail.refund_paise == detail.paid_paise - detail.fee_paise)
    if tool.tool == "get_pnr_status":
        return isinstance(detail, PNRStatus) and detail.travellers > 0 and bool(re.fullmatch(r"\d{5}", detail.train_number))
    if tool.tool == "get_train_running_status":
        return isinstance(detail, RunningStatus) and detail.train_number == request.train_number and detail.delay_minutes >= 0
    if tool.tool == "get_cancellation_policy":
        return (isinstance(detail, CancellationPolicy) and detail.mode == request.mode
                and detail.fee_paise >= 0 and detail.cutoff_hours > 0)
    return False


class GroundedRenderer:
    def __init__(self, registry):
        self.registry = registry

    def name(self, identifier, language, spoken):
        entity = self.registry.entities.get(identifier)
        if not entity:
            raise ValueError("unknown canonical entity")
        value = entity.name
        if spoken:
            if language == "hi":
                city = self.registry.entities[f"city:{entity.city}"]
                city_native = next((alias for alias in city.aliases if re.search(r"[\u0900-\u097f]", alias)), city.name)
                native = next((alias for alias in entity.aliases
                               if re.search(r"[\u0900-\u097f]", alias) and not re.search("[A-Za-z]", alias)), None)
                if native:
                    value = native
                elif entity.kind == "airport":
                    value = f"{city_native} हवाई अड्डा"
            value = re.sub(r"\b[A-Z]{2,5}\b", lambda match: " ".join(match.group()), value)
        return value

    def render(self, result, language, *, topic=None, preference=False, fallback=False, concise=False):
        def text(parts, kind):
            return Reply(result.session_id, result.turn_id, result.generation_id, language, " ".join(parts), tuple(parts), kind)

        if result.comparison_results:
            return self.comparison_reply(result, language)
        if result.referenced_result:
            card = result.referenced_result
            label = "simulated option" if result.referenced_simulated else card.name or "scheduled option"
            when = f" It leaves at {clock(card.departure, language, True)}." if card.departure else ""
            return text((f"That is the {label}.{when}",), "result_reference")
        if result.dialogue_state.last_update.action == "ACKNOWLEDGE" and re.search(
            r"thank|धन्यवाद|shukriya|शुक्रिया", result.committed_transcript, re.I
        ):
            return text((pick(language, "You're welcome!", "आपका स्वागत है!", "Koi baat nahi!"),), "unrelated")
        if result.clarification and result.clarification.slot == "selection":
            return text((result.clarification.question,), "clarification")
        tool = result.tool_result
        if re.fullmatch(r"(?:hi|hello|hey|namaste|namaskar|नमस्ते|नमस्कार)[.!? ]*",
                        result.committed_transcript.strip(), re.I):
            return text((pick(language, "Hi! Where would you like to travel?", "नमस्ते! आप कहाँ जाना चाहेंगे?",
                              "Hi! Aap kahan jaana chahenge?"),), "greeting")
        if result.intent.confidence == "unrelated":
            if re.fullmatch(r"(?:okay|ok|cool|all right|alright|thanks|thank you)[.! ]*",
                            result.committed_transcript.strip(), re.I):
                return text((pick(language, "Of course.", "ज़रूर।", "Zaroor."),), "unrelated")
            return text((pick(language, "I’ll keep your current journey. Tell me if you want to change anything.",
                              "मैं आपकी मौजूदा यात्रा रखूँगा। कोई बदलाव चाहिए तो बताइए।",
                              "Main current journey rakhunga. Koi change chahiye toh bataiye."),), "unrelated")
        if tool and not tool.simulated:
            provider = "Aviationstack" if tool.source.provider == "aviationstack" else "RailRadar"
            errors = {
                "unsupported_future": "I can check real-time flight information, but I don't have future ticket availability for that date.",
                "unsupported_feature": "This information is unavailable from my current travel provider.",
                "invalid_credentials": "This travel provider is unavailable. Its credentials need to be checked.",
                "subscription_restricted": "This information isn't included in the current provider subscription.",
                "quota_exhausted": "This travel provider has reached its monthly request limit.",
                "rate_limit": "The travel provider has temporarily rate-limited searches. Please try again shortly.",
                "timeout": "The travel provider took too long to reply. Please try again.",
                "class_unverified": "I found trains, but couldn’t verify that class. Would you like to see the schedules without a class filter?",
                "no_matching_class": "None of the matching schedules list that class. Would you like to try another class?",
                "no_matching_time": "The provider returned no results matching your requested time in the checked data.",
                "no_availability": "The provider returned no matching records for this route and date.",
            }
            if tool.error:
                if tool.error == "no_availability" and tool.source.coverage_limited:
                    return text(("I found no matching records in the provider pages I checked. Results may be incomplete.",), "tool_error")
                return text((errors.get(tool.error, "I couldn't verify a travel result from the provider."),), "tool_error")
            if tool.cards:
                n = len(tool.cards)
                kind = {"flight_tracking": "tracked flights", "flight_schedule": "scheduled flights",
                        "rail_schedule": "scheduled trains"}[tool.source.data_type]
                if n == 1:
                    kind = kind.removesuffix("s")
                display = f"{n} {kind} from {provider}. Fare unavailable from this provider."
                if tool.source.coverage_limited:
                    display += " The results cover part of the provider data."
                if result.validated_slots.travel_class:
                    if all(card.confirmed_class for card in tool.cards):
                        display += " The schedules list the requested class. Seat availability is unverified."
                    else:
                        display += " Requested class and seat availability are unverified."
                if result.validated_slots.budget_paise:
                    spoken = pick(language, "I've noted your budget. My provider doesn't include ticket prices for this search.",
                                  "मैंने आपका बजट नोट किया है। इस खोज के लिए टिकट का किराया उपलब्ध नहीं है।",
                                  "Budget note kar liya hai. Is search ke liye ticket price available nahi hai.")
                else:
                    tomorrow = result.validated_slots.travel_date == result.reference_time.date() + timedelta(days=1)
                    label = ("train" if n == 1 else "trains") if tool.source.data_type == "rail_schedule" else kind
                    when = " for tomorrow" if tomorrow else ""
                    spoken = pick(language, f"I found {number(n, language)} {label}{when}. Ticket prices aren't available.",
                                  f"{number(n, language)} परिणाम मिले। किराया उपलब्ध नहीं है।",
                                  f"{number(n, language)} {kind} mile. Fare available nahi hai.")
                return Reply(result.session_id, result.turn_id, result.generation_id, language, display,
                             (spoken,), "live_provider")
            if isinstance(tool.detail, RunningStatus):
                delay = tool.detail.delay_minutes
                phrase = (f"RailRadar reports a delay of {number(delay, language)} minutes." if delay > 0
                          else "RailRadar reports no delay for this service.")
                return text((phrase,), "live_provider")
        if preference:
            return text((pick(language, "I'll reply in English.", "मैं हिंदी में जवाब दूँगा।", "Main Hinglish mein reply karunga."),), "language")
        if result.clarification:
            clarification = result.clarification
            slot = clarification.slot
            if result.effective_intent == "general_travel_query" and slot == "intent":
                return text((pick(language, *TOPICS[topic or "support"]),), "fallback" if fallback else "general")
            if result.intent.confidence == "unsupported_action" or slot == "intent" and not result.effective_intent:
                return text((pick(language, *TOPICS["support"]),), "unsupported" if result.intent.confidence == "unsupported_action" else "clarification")
            attempts = result.dialogue_state.clarification_attempts.get(slot, clarification.attempts)
            prompt = clarification_prompt(slot, language, attempts=attempts, exhausted=clarification.exhausted)
            if slot in ("travel_date", "return_date") and not clarification.exhausted:
                if clarification.question == "Which month?":
                    prompt = pick(language, "Which month?", "कौन सा महीना?", "Kaunsa maheena?")
                elif clarification.question.startswith("Which day of that month"):
                    prompt = pick(language, clarification.question, "उस महीने की कौन सी तारीख़?",
                                  "Us maheene ki kaunsi tareekh?")
                elif clarification.question.startswith(("Which travel date", "What is the correct travel date")):
                    prompt = pick(language, "Which date should I use? You can say the day and month.",
                                  "कौन सी तारीख़ चुनूँ? दिन और महीना बताइए।",
                                  "Kaunsi tareekh chahiye? Din aur maheena bataiye.")
            options = [self.registry.entities[key] for key in clarification.options[:3]
                       if key in self.registry.entities]
            if concise and len(options) == 1 and clarification.candidates_from_evidence and not clarification.exhausted:
                entity = options[0]
                city = self.registry.entities.get("city:"+entity.city)
                name = (city.name + " Airport") if city and entity.kind == "airport" else entity.name
                return text((pick(language, f"Do you mean {name}?", f"क्या आपका मतलब {name} है?",
                                  f"Kya aapka matlab {name} hai?"),), "clarification")
            if concise and len(options) > 1 and slot in ("origin", "destination") and not clarification.exhausted:
                names = ", ".join(self.name(entity.id, language, True) for entity in options)
                display = clarification.question + " " + ", ".join(entity.name for entity in options) + "."
                station = options[0].kind == "station"
                where = self.registry.entities.get("city:" + options[0].city) if all(
                    entity.city == options[0].city for entity in options) else None
                city = " in " + where.name if where else ""
                kind = "station" if station else "airport"
                kind_hi = "स्टेशन" if station else "हवाई अड्डा"
                spoken = pick(language, f"Which {kind}{city} should I use? {names}?",
                              f"कौन सा {kind_hi} चुनूँ? {names}?",
                              f"Kaun sa {kind} chahiye? {names}?")
                return Reply(result.session_id, result.turn_id, result.generation_id, language, display,
                             (spoken,), "clarification")
            if concise and not options and slot in ("origin", "destination"):
                city = result.dialogue_state.journey_cities.get(slot)
                entity = self.registry.entities.get("city:" + city) if city else None
                if entity:
                    kind = "station" if result.dialogue_state.mode == "rail" else "airport"
                    name = entity.name
                    if clarification.question.startswith("I don't have a supported"):
                        return text((clarification.question,), "clarification")
                    return text((pick(language, f"Which {kind} in {name} should I use?",
                                      f"{name} में कौन सा {'स्टेशन' if kind == 'station' else 'हवाई अड्डा'} चुनूँ?",
                                      f"{name} mein kaun sa {kind} chahiye?"),), "clarification")
            if options and slot in ("origin", "destination") and clarification.candidates_from_evidence:
                names = [self.name(entity.id, language, True) for entity in options]
                candidate_note = pick(language, "Supported candidates:", "समर्थित संभावित स्थान:", "Supported candidates:")
                display = prompt + " " + candidate_note + " " + ", ".join(entity.name for entity in options) + "."
                speech_prompt = prompt + " " + candidate_note + " " + ", ".join(names) + "."
                return Reply(result.session_id, result.turn_id, result.generation_id, language, display,
                             (speech_prompt,), "clarification")
            return text((prompt,), "clarification")
        if not result.tool_result and not result.error:
            return text((pick(language, *TOPICS[topic or "support"]),), "fallback" if fallback else "general")
        if result.error or (result.tool_result and result.tool_result.error):
            key = result.error or result.tool_result.error
            return text((pick(language, *ERRORS.get(key, ERRORS["failure"])),), "tool_error")
        try:
            if not grounded(result):
                raise ValueError("invalid result")
            displayed = " ".join(self.facts(result, language, False))
            outbound = [row for row in result.tool_result.offers if row.leg == "outbound"]
            if concise and outbound:
                offer = min(outbound, key=lambda row: (row.fare_paise, row.departure))
                price = money(offer.fare_paise, language, True)
                price_label = money(offer.fare_paise, language, False)
                count = number(len(outbound), language)
                option = "option" if len(outbound) == 1 else "options"
                cabin = {"3ac": " AC 3 Tier", "2ac": " AC 2 Tier", "sleeper": " Sleeper"}.get(
                    result.validated_slots.travel_class, "")
                spoken = pick(language, f"I found {count} simulated{cabin} {option}. The lowest total fare is {price}.",
                              f"{count} सिम्युलेटेड{cabin} विकल्प मिले। सबसे कम कुल किराया {price} है।",
                              f"{count} simulated{cabin} {option} mile. Sabse kam total fare {price} hai.")
                displayed = pick(language, f"{len(outbound)} simulated{cabin} {option}. Lowest total fare {price_label}.",
                                 f"{count} सिम्युलेटेड{cabin} विकल्प। सबसे कम कुल किराया {price_label} है।",
                                 f"{count} simulated{cabin} {option}. Sabse kam total fare {price_label} hai.")
                return Reply(result.session_id, result.turn_id, result.generation_id, language, displayed, (spoken,), "grounded")
            return Reply(result.session_id, result.turn_id, result.generation_id, language, displayed,
                         self.facts(result, language, True), "grounded")
        except (ValueError, TypeError, KeyError):
            return text((pick(language, *ERRORS["failure"]),), "invalid_result")

    def comparison_reply(self, result, language):
        summaries = []
        fares = {}
        simulation = set()
        for mode, tool in result.comparison_results.items():
            label = "flights" if mode == "air" else "trains"
            singular = label[:-1]
            hindi = "उड़ान" if mode == "air" else "ट्रेन"
            rows = [offer for offer in tool.offers if offer.leg == "outbound"] if tool.simulated else tool.cards
            if tool.error or not rows:
                qualifier = "simulated" if tool.simulated else "verified"
                summaries.append(pick(language, f"I couldn't find {qualifier} {label} for this trip.",
                                      f"इस यात्रा के लिए {hindi} का कोई विकल्प नहीं मिला।",
                                      f"Is trip ke liye {qualifier} {label} nahi mile."))
                continue
            simulation.add(tool.simulated)
            durations = [row.duration_minutes for row in rows if row.duration_minutes is not None]
            qualifier = "simulated" if tool.simulated else "scheduled"
            if durations:
                hours, minutes = divmod(min(durations), 60)
                h_unit = "hour" if hours == 1 else "hours"
                m_unit = "minute" if minutes == 1 else "minutes"
                spoken = " ".join(part for part in (f"{number(hours, language)} {h_unit}" if hours else "",
                                                     f"{number(minutes, language)} {m_unit}" if minutes else "") if part)
                hi_duration = " ".join(part for part in (f"{number(hours, language)} घंटे" if hours else "",
                                                          f"{number(minutes, language)} मिनट" if minutes else "") if part)
                summaries.append(pick(language, f"The quickest {qualifier} {singular} shown takes {spoken}.",
                                      f"दिखाई गई सबसे तेज़ {'सिम्युलेटेड ' if tool.simulated else ''}{hindi} में {hi_duration} लगेंगे।",
                                      f"Sabse jaldi {qualifier} {singular} ko {spoken} lagte hain."))
            else:
                count = number(len(rows), language)
                summaries.append(pick(language, f"I found {count} {qualifier} {label}.",
                                      f"{hindi} के {count} {'सिम्युलेटेड ' if tool.simulated else ''}विकल्प मिले।",
                                      f"{count} {qualifier} {label} mile."))
            values = [row.fare_paise if tool.simulated else row.total_fare_paise for row in rows]
            if values and all(value is not None for value in values):
                fares[mode] = min(values)
        if len(fares) == 2 and len(simulation) == 1:
            air, rail = (money(fares[mode], language, True) for mode in ("air", "rail"))
            label = "simulated " if True in simulation else ""
            summaries.append(pick(language, f"The lowest {label}totals are {air} for flights and {rail} for trains.",
                                  f"{'सिम्युलेटेड ' if label else ''}सबसे कम कुल किराया उड़ान का {air} और ट्रेन का {rail} है।",
                                  f"Sabse kam {label}total flight ka {air} aur train ka {rail} hai."))
        else:
            summaries.append(pick(language, "I can't compare ticket prices with the fares available.",
                                  "उपलब्ध जानकारी से टिकट के किरायों की तुलना नहीं कर सकता।",
                                  "Available fares se ticket prices compare nahi kar sakta."))
        return Reply(result.session_id, result.turn_id, result.generation_id, language,
                     " ".join(summaries), tuple(summaries), "comparison")

    def facts(self, result, language, spoken):
        tool, request = result.tool_result, result.tool_arguments
        def say(en, hi, hinglish):
            return pick(language, en, hi, hinglish)

        def n(value):
            return number(value, language) if spoken else str(value)

        def fare(value):
            return money(value, language, spoken)

        def ident(value):
            return code(value, language, spoken)

        if tool.offers:
            outbound = sorted((row for row in tool.offers if row.leg == "outbound"),
                              key=lambda row: (row.fare_paise, row.departure))
            offer = outbound[0]
            origin, destination = (self.name(key, language, spoken) for key in (offer.origin, offer.destination))
            service = ident(offer.service_number)
            date = day(offer.departure, language, spoken)
            leave, arrive = (clock(ts, language, spoken) for ts in (offer.departure, offer.arrival))
            price_value = fare(offer.fare_paise)
            count = n(offer.passengers)
            passenger_noun = "passenger" if offer.passengers == 1 else "passengers"
            opening = say(f"A simulated option from {origin} to {destination} on {date}.",
                          f"{date} को {origin} से {destination} का एक सिम्युलेटेड विकल्प है।",
                          f"{date} ko {origin} se {destination} ka ek simulated option hai.")
            service_text = say(f"Service {service} departs at {leave} and arrives at {arrive}.",
                               f"सेवा {service}, {leave} निकलती है और {arrive} पहुँचती है।",
                               f"Service {service}, {leave} niklegi aur {arrive} pahunchegi.")
            price = say(f"The outbound fare is {price_value} for {count} {passenger_noun}." if request.return_date else f"The fare is {price_value} for {count} {passenger_noun}.",
                        f"{count} यात्रियों का {'जाने का ' if request.return_date else ''}किराया {price_value} है।",
                        f"{count} passengers ka {'outbound ' if request.return_date else ''}fare {price_value} hai.")
            if request.return_date:
                pair = next(row for row in tool.offers if row.id in offer.paired_offer_ids)
                return opening, service_text, price, say(
                    f"A matching return departs at {clock(pair.departure, language, spoken)} on {day(pair.departure, language, spoken)}. Its fare is {fare(pair.fare_paise)}.",
                    f"वापसी {day(pair.departure, language, spoken)} को {clock(pair.departure, language, spoken)} निकलेगी। वापसी का किराया {fare(pair.fare_paise)} है।",
                    f"Matching return {day(pair.departure, language, spoken)} ko {clock(pair.departure, language, spoken)} niklegi. Return fare {fare(pair.fare_paise)} hai.",
                )
            if tool.tool == "compare_fares" and len(outbound) > 1:
                alternative = fare(outbound[1].fare_paise)
                return opening, service_text, price, say(
                    f"The next simulated fare is {alternative}.",
                    f"अगला सिम्युलेटेड किराया {alternative} है।",
                    f"Agla simulated fare {alternative} hai.",
                )
            return opening, service_text, price
        detail = tool.detail
        if isinstance(detail, PNRStatus):
            status = {"confirmed": ("confirmed","पुष्ट","confirmed"), "waitlisted": ("waitlisted","प्रतीक्षा सूची में","waitlist mein"),
                      "rac": ("R A C","आर ए सी","R A C")}[detail.status]
            return (say(f"Simulated PNR status is {pick(language, *status)} for {n(detail.travellers)} passengers on train {ident(detail.train_number)}.",
                        f"ट्रेन {ident(detail.train_number)} में {n(detail.travellers)} यात्रियों की सिम्युलेटेड स्थिति {pick(language, *status)} है।",
                        f"Train {ident(detail.train_number)} mein {n(detail.travellers)} passengers ka simulated status {pick(language, *status)} hai."),)
        if isinstance(detail, RunningStatus):
            return (say(f"Simulated status: train {ident(detail.train_number)} shows a delay of {n(detail.delay_minutes)} minutes.",
                        f"सिम्युलेटेड स्थिति में ट्रेन {ident(detail.train_number)} {n(detail.delay_minutes)} मिनट देर से है।",
                        f"Simulated status mein train {ident(detail.train_number)} {n(detail.delay_minutes)} minute late hai."),)
        if isinstance(detail, RefundQuote):
            return (say(f"The simulated refund is {fare(detail.refund_paise)} after a fee of {fare(detail.fee_paise)}.",
                        f"{fare(detail.fee_paise)} शुल्क के बाद सिम्युलेटेड रिफंड {fare(detail.refund_paise)} है।",
                        f"{fare(detail.fee_paise)} fee ke baad simulated refund {fare(detail.refund_paise)} hai."),)
        if isinstance(detail, CancellationPolicy):
            return (say(f"The simulated policy has a {fare(detail.fee_paise)} fee and a {n(detail.cutoff_hours)} hour cutoff.",
                        f"सिम्युलेटेड नीति में {fare(detail.fee_paise)} शुल्क और {n(detail.cutoff_hours)} घंटे की समय सीमा है।",
                        f"Simulated policy mein {fare(detail.fee_paise)} fee aur {n(detail.cutoff_hours)} ghante ka cutoff hai."),)
        raise ValueError("unsupported result")
