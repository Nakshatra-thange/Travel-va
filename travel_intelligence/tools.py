"""Deterministic simulated travel tools. No inventory, mutation or payment APIs."""

import asyncio
from datetime import date, datetime, time, timedelta
from hashlib import blake2b
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from .parsing import IST

INTENT_TO_TOOL = {
    "search_trains": "search_trains", "search_flights": "search_flights",
    "check_pnr_status": "get_pnr_status", "check_train_running_status": "get_train_running_status",
    "compare_fares": "compare_fares", "cancellation_policy": "get_cancellation_policy",
    "refund_query": "calculate_refund",
}
ToolName = Literal["search_trains", "search_flights", "get_pnr_status", "get_train_running_status",
                   "compare_fares", "get_cancellation_policy", "calculate_refund"]
Failure = Literal["no_availability", "invalid_location", "invalid_pnr", "timeout",
                  "rate_limit", "stale_quote", "malformed_response", "invalid_request", "stale_generation", "backend_error",
                  "invalid_credentials", "subscription_restricted", "quota_exhausted",
                  "unsupported_future", "unsupported_feature", "provider_unavailable",
                  "no_matching_time", "over_budget", "class_unverified", "no_matching_class"]


class Request(BaseModel):
    model_config = {"extra": "forbid"}
    tool: ToolName
    origin: str | None = None
    destination: str | None = None
    travel_date: date | None = None
    return_date: date | None = None
    passengers: int = Field(default=1, ge=1, le=99)
    adults: int | None = Field(default=None, ge=0, le=99)
    children: int | None = Field(default=None, ge=0, le=99)
    budget_paise: int | None = Field(default=None, gt=0)
    budget_per_person: bool | None = None
    departure_time: str | None = None
    arrival_time: str | None = None
    departure_relation: Literal["before", "after"] | None = None
    arrival_relation: Literal["before", "after"] | None = None
    travel_class: str | None = None
    seat: str | None = None
    train_number: str | None = Field(default=None, pattern=r"^[0-9]{5}$")
    flight_number: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,3}[0-9]{1,4}$")
    pnr: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    mode: Literal["rail", "air"] | None = None
    quote_expires_at: datetime | None = None

    @model_validator(mode="after")
    def validate_request(self):
        if (self.tool == "search_trains" and self.mode == "air"
                or self.tool == "search_flights" and self.mode == "rail"):
            raise ValueError("Mode conflicts with the tool")
        if self.tool in ("search_trains", "search_flights", "compare_fares"):
            if not all((self.origin, self.destination, self.travel_date)) or self.origin == self.destination:
                raise ValueError("A valid route and travel date are required")
        if self.return_date and (not self.travel_date or self.return_date < self.travel_date):
            raise ValueError("Return date precedes departure")
        if self.tool in ("get_pnr_status", "calculate_refund") and not self.pnr:
            raise ValueError("A PNR is required")
        if self.tool == "get_train_running_status" and not self.train_number:
            raise ValueError("A train number is required")
        if self.tool in ("get_cancellation_policy", "compare_fares") and not self.mode:
            raise ValueError("A travel mode is required")
        breakdown = (self.adults or 0) + (self.children or 0)
        if breakdown > self.passengers or (self.adults is not None and self.children is not None
                                           and breakdown != self.passengers):
            raise ValueError("Passenger counts conflict")
        if self.quote_expires_at and self.quote_expires_at.tzinfo is None:
            raise ValueError("The quote expiry must include a timezone")
        for preference in (self.departure_time, self.arrival_time):
            if preference and preference not in ("morning", "afternoon", "evening", "night"):
                time.fromisoformat(preference)
        return self


class Offer(BaseModel):
    id: str
    service_number: str
    origin: str
    destination: str
    departure: datetime
    arrival: datetime
    duration_minutes: int = Field(gt=0)
    travel_class: str
    seats_available: int = Field(ge=0)
    passengers: int = Field(ge=1)
    fare_paise: int = Field(gt=0)
    currency: Literal["INR"] = "INR"
    quoted_at: datetime
    expires_at: datetime
    leg: Literal["outbound", "return"]
    paired_offer_ids: list[str] = Field(default_factory=list)


class PNRStatus(BaseModel):
    status: Literal["confirmed", "waitlisted", "rac"]
    train_number: str
    travellers: int


class RunningStatus(BaseModel):
    train_number: str
    delay_minutes: int
    last_reported_at: datetime


class CancellationPolicy(BaseModel):
    mode: Literal["rail", "air"]
    fee_paise: int
    cutoff_hours: int
    currency: Literal["INR"] = "INR"


class RefundQuote(BaseModel):
    paid_paise: int
    fee_paise: int
    refund_paise: int
    currency: Literal["INR"] = "INR"


class TravelCard(BaseModel):
    service_number: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, max_length=150)
    origin: str
    destination: str
    origin_name: str | None = None
    destination_name: str | None = None
    origin_city: str | None = None
    destination_city: str | None = None
    departure: datetime | None = None
    arrival: datetime | None = None
    arrival_local_time: str | None = None
    actual_departure: datetime | None = None
    actual_arrival: datetime | None = None
    duration_minutes: int | None = Field(default=None, gt=0)
    status: str | None = None
    stops: int | None = Field(default=None, ge=0)
    passengers: int = Field(ge=1, le=99)
    requested_class: str | None = None
    confirmed_class: str | None = None
    provider_aliases: list[str] = Field(default_factory=list)
    origin_code: str | None = None
    destination_code: str | None = None
    fare_per_person_paise: int | None = Field(default=None, gt=0)
    total_fare_paise: int | None = Field(default=None, gt=0)


class TravelSource(BaseModel):
    provider: Literal["aviationstack", "railradar"]
    data_type: Literal["flight_tracking", "flight_schedule", "rail_schedule", "rail_running_status", "unavailable"]
    retrieved_at: datetime
    coverage_limited: bool = False
    fare_unavailable: bool = True


class ToolResult(BaseModel):
    tool: ToolName
    simulated: bool = True
    source: TravelSource | None = None
    cards: list[TravelCard] = Field(default_factory=list, max_length=12)
    offers: list[Offer] = Field(default_factory=list)
    detail: PNRStatus | RunningStatus | CancellationPolicy | RefundQuote | None = None
    error: Failure | None = None
    attempts: int = 1

    @model_validator(mode="after")
    def preserve_provenance(self):
        if self.simulated and (self.source or self.cards) or not self.simulated and (not self.source or self.offers):
            raise ValueError("Live results and simulated inventory must remain separate")
        return self


class ToolFailure(Exception):
    def __init__(self, code):
        self.code = code


def validate_locations(registry, request):
    kind = "airport" if request.tool == "search_flights" or request.mode == "air" else "station"
    for key in (request.origin, request.destination):
        if key is not None and (key not in registry.entities or registry.entities[key].kind != kind):
            raise ToolFailure("invalid_location")


class MockTravel:
    def __init__(self, registry):
        self.registry = registry

    @staticmethod
    def matches_preference(value, preference, relation=None):
        if not preference:
            return True
        periods = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 22)}
        if preference == "night":
            return value.hour >= 22 or value.hour < 5
        if preference in periods:
            start, end = periods[preference]
            return start <= value.hour < end
        target = time.fromisoformat(preference)
        if relation == "before":
            return value.time() <= target
        if relation == "after":
            return value.time() >= target
        minutes = abs((value.hour*60 + value.minute) - (target.hour*60 + target.minute))
        return min(minutes, 1440 - minutes) <= 60

    async def execute(self, request, now):
        validate_locations(self.registry, request)
        if request.quote_expires_at and request.quote_expires_at <= now:
            raise ToolFailure("stale_quote")
        if request.pnr and (request.pnr.startswith("0") or len(set(request.pnr)) <= 1):
            raise ToolFailure("invalid_pnr")
        if request.tool == "get_pnr_status":
            detail = PNRStatus(status=("confirmed", "waitlisted", "rac")[int(request.pnr[-1]) % 3],
                               train_number="12951", travellers=1 + int(request.pnr[-2]) % 4)
        elif request.tool == "get_train_running_status":
            detail = RunningStatus(train_number=request.train_number, delay_minutes=int(request.train_number[-2:]) % 30,
                                   last_reported_at=now)
        elif request.tool == "get_cancellation_policy":
            detail = CancellationPolicy(mode=request.mode, fee_paise=12000 if request.mode == "rail" else 150000,
                                        cutoff_hours=4 if request.mode == "rail" else 2)
        elif request.tool == "calculate_refund":
            paid = 85000 + int(request.pnr[-2:]) * 1000
            detail = RefundQuote(paid_paise=paid, fee_paise=12000, refund_paise=paid-12000)
        else:
            return self.search(request, now)
        return ToolResult(tool=request.tool, detail=detail)

    def search(self, request, now):
        air = request.tool == "search_flights" or request.mode == "air"
        if request.travel_date < now.date() or request.travel_date > now.date()+timedelta(days=180):
            raise ToolFailure("invalid_request")
        if request.return_date and request.return_date > now.date()+timedelta(days=180):
            raise ToolFailure("invalid_request")
        legs = [(request.origin, request.destination, request.travel_date, "outbound")]
        if request.return_date:
            legs.append((request.destination, request.origin, request.return_date, "return"))
        offers = []
        classes = ("economy", "business") if air else ("sleeper", "3ac", "2ac")
        for origin, destination, day, leg in legs:
            found = []
            for index, hour in enumerate((6, 9, 12, 15, 18, 21)):
                cls = classes[index % len(classes)]
                if request.travel_class and request.travel_class != cls:
                    continue
                seed = blake2b(f"{origin}/{destination}/{day}/{index}".encode(), digest_size=6).hexdigest()
                value = int(seed, 16)
                service = f"SIM{1000 + value % 9000}" if air else str(10000 + value % 90000)
                requested_service = request.flight_number if air else request.train_number
                if requested_service and requested_service != service:
                    continue
                departure = datetime.combine(day, time(hour, (value % 4)*15), IST)
                duration = (70 + value % 96) if air else (180 + value % 720)
                arrival = departure + timedelta(minutes=duration)
                if (departure <= now or not self.matches_preference(departure, request.departure_time, request.departure_relation)
                        or not self.matches_preference(arrival, request.arrival_time, request.arrival_relation)):
                    continue
                available = value % 55
                total = ((280000 if air else 35000) + index*8500 + (value % 120)*100) * request.passengers
                if available < request.passengers or request.budget_paise and total > request.budget_paise * (request.passengers if request.budget_per_person else 1):
                    continue
                found.append(Offer(id=f"mock-{seed}", service_number=service, origin=origin, destination=destination, departure=departure,
                                   arrival=arrival, duration_minutes=duration, travel_class=cls,
                                   seats_available=available, passengers=request.passengers, fare_paise=total,
                                   quoted_at=now, expires_at=now+timedelta(minutes=10), leg=leg))
            if not found:
                raise ToolFailure("no_availability")
            offers.extend(sorted(found, key=lambda offer: (offer.fare_paise, offer.departure)))
        if request.return_date:
            for outbound in (offer for offer in offers if offer.leg == "outbound"):
                for inbound in (offer for offer in offers if offer.leg == "return"):
                    if inbound.departure < outbound.arrival:
                        continue
                    if request.budget_paise and outbound.fare_paise + inbound.fare_paise > request.budget_paise * (request.passengers if request.budget_per_person else 1):
                        continue
                    outbound.paired_offer_ids.append(inbound.id)
                    inbound.paired_offer_ids.append(outbound.id)
            offers = [offer for offer in offers if offer.paired_offer_ids]
            if not offers:
                raise ToolFailure("no_availability")
        return ToolResult(tool=request.tool, offers=offers)


class Dispatcher:
    def __init__(self, backend, timeout=1, registry=None):
        from .registry import Registry

        self.backend, self.timeout = backend, timeout
        self.registry = registry or getattr(backend, "registry", None) or Registry()

    def failure(self, request, code, attempts=1):
        factory = getattr(self.backend, "failure", None)
        if factory:
            return factory(request, code, attempts)
        return ToolResult(tool=request.tool, error=code, attempts=attempts)

    async def run(self, request, now, current):
        if not current():
            return self.failure(request, "stale_generation", 0)
        try:
            validate_locations(self.registry, request)
        except ToolFailure as error:
            return self.failure(request, error.code, 0)
        for attempt in (1, 2):
            if not current():
                return self.failure(request, "stale_generation", attempt-1)
            try:
                async with asyncio.timeout(self.timeout):
                    raw = await self.backend.execute(request, now)
                    result = ToolResult.model_validate(raw.model_dump() if isinstance(raw, ToolResult) else raw)
                    detail = {"get_pnr_status": PNRStatus, "get_train_running_status": RunningStatus,
                              "get_cancellation_policy": CancellationPolicy, "calculate_refund": RefundQuote}
                    expected = detail.get(request.tool)
                    valid = isinstance(result.detail, expected) if expected else bool(result.offers)
                    if not result.simulated:
                        valid = bool(result.cards) and all(
                            card.origin == request.origin and card.destination == request.destination
                            and card.passengers == request.passengers for card in result.cards
                        ) if request.origin else isinstance(result.detail, expected) if expected else False
                    if result.tool != request.tool or (not result.error and not valid):
                        raise ToolFailure("malformed_response")
                if not current():
                    return self.failure(request, "stale_generation", attempt)
                if (result.error == "provider_unavailable" and not result.simulated and attempt == 1):
                    await asyncio.sleep(.15)
                    continue
                return result.model_copy(update={"attempts": attempt})
            except TimeoutError:
                error = "timeout"
            except ValidationError:
                error = "malformed_response"
            except ToolFailure as exc:
                error = exc.code
            except Exception:
                error = "backend_error"
            if not current():
                return self.failure(request, "stale_generation", attempt)
            if error not in ("timeout", "rate_limit") or attempt == 2:
                return self.failure(request, error, attempt)
            await asyncio.sleep(.025)
        raise AssertionError("Retry budget exhausted")
