"""Bounded app-local adapters for Aviationstack tracking and RailRadar schedules."""

from contextvars import ContextVar
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol

from aiohttp import ClientError, ClientSession, ClientTimeout
from pydantic import ValidationError

from .parsing import IST
from .tools import MockTravel, Request, RunningStatus, ToolFailure, ToolResult, TravelCard, TravelSource


class TravelProvider(Protocol):
    async def execute(self, request: Request, now: datetime) -> ToolResult: ...


provider_debug = ContextVar("travel_provider_debug", default=None)


def error_fields(payload):
    raw = payload.get("error") if isinstance(payload, dict) else payload
    if isinstance(raw, dict):
        return {key: str(raw[key]) for key in ("code", "type", "message", "info")
                if isinstance(raw.get(key), (str, int))}
    return {"message": raw} if isinstance(raw, str) else {}


def classify_failure(status, data, monthly):
    error = error_fields(data)
    identifier = error.get("code") or error.get("type") or ""
    code = identifier.casefold()
    message = (error.get("message", "") + " " + error.get("info", "")).casefold()
    if code in {"usage_limit_reached", "monthly_limit_reached"} or (
            status == 429 and (monthly == "0" or "monthly quota" in message or "monthly request limit" in message)):
        return "quota_exhausted"
    if status == 429 or code in {"rate_limit_reached", "too_many_requests"}:
        return "rate_limit"
    if status == 401 or code in {"invalid_access_key", "missing_access_key", "invalid_api_key"}:
        return "invalid_credentials"
    if status in (402, 403) or code in {"function_access_restricted", "https_access_restricted"}:
        return "subscription_restricted"
    if status == 404:
        return "no_availability"
    if status >= 500:
        return "provider_unavailable"
    if status >= 400 or error or data.get("success") is False:
        return "invalid_request"
    return None


def timestamp(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo else None


class JsonProvider:
    def __init__(self, http, key, host, *, access_parameter=False):
        self.http, self.key, self.host = http, key, host
        self.access_parameter = access_parameter

    async def get(self, endpoint, params=None):
        query = dict(params or {})
        headers = {}
        if self.access_parameter:
            query["access_key"] = self.key
        else:
            headers["X-Api-Key"] = self.key
        try:
            async with self.http.get(f"https://{self.host}/v1/{endpoint}", params=query,
                                     headers=headers, allow_redirects=False) as response:
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, ClientError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {"error": payload} if isinstance(payload, str) else {}
                limits = {name: response.headers[name] for name in
                          ("Retry-After", "X-RateLimit-Remaining-Month") if name in response.headers}
                error = classify_failure(response.status, payload, limits.get("X-RateLimit-Remaining-Month"))
                debug = provider_debug.get()
                if debug:
                    body = {k: re.sub(r"https?://\S+", "[url]", v.replace(self.key, "[redacted]") if self.key else v)[:300]
                            for k, v in error_fields(payload).items()} if error else {}
                    debug("travel_provider_http", host=self.host, endpoint=endpoint,
                          params=dict(params or {}), status=response.status,
                          provider_error=body, limits=limits, classification=error)
                if error:
                    raise ToolFailure(error)
                if "data" not in payload or 300 <= response.status < 400:
                    raise ToolFailure("malformed_response")
                return payload
        except ClientError:
            raise ToolFailure("provider_unavailable") from None


def flight_card(row, request):
    dep, arr = row["departure"], row["arrival"]
    if (dep["iata"], arr["iata"]) != (request.origin.split(":")[1], request.destination.split(":")[1]):
        return None
    if row.get("flight_date") != request.travel_date.isoformat():
        return None
    flight = row["flight"]
    number = flight.get("iata") or flight.get("icao") or flight.get("number")
    if request.flight_number and number != request.flight_number:
        return None
    start, end = timestamp(dep.get("scheduled")), timestamp(arr.get("scheduled"))
    duration = int((end-start).total_seconds()/60) if start and end and end > start else None
    return TravelCard(service_number=number, name=(row.get("airline") or {}).get("name"),
                      origin=request.origin, destination=request.destination,
                      origin_name=dep.get("airport"), destination_name=arr.get("airport"),
                      departure=start, arrival=end, duration_minutes=duration,
                      actual_departure=timestamp(dep.get("actual")), actual_arrival=timestamp(arr.get("actual")),
                      status=row.get("flight_status"), stops=row.get("stops") if type(row.get("stops")) is int else None,
                      passengers=request.passengers, requested_class=request.travel_class)


def future_card(row, request):
    dep, arr = row["departure"], row["arrival"]
    if (dep["iataCode"], arr["iataCode"]) != (request.origin.split(":")[1], request.destination.split(":")[1]):
        return None
    flight = row["flight"]
    number = flight.get("iataNumber") or flight.get("icaoNumber") or flight.get("number")
    if request.flight_number and request.flight_number != number:
        return None
    weekday = row.get("weekday")
    if weekday is not None and str(weekday) != str(request.travel_date.isoweekday()):
        return None

    def local_datetime(raw):
        # Future schedules can return either a local wall-clock or a dated
        # timestamp. Canonical registry routes here are domestic India.
        if not isinstance(raw, str):
            return None
        try:
            value = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return value if value.tzinfo else value.replace(tzinfo=IST)

    start = local_datetime(dep.get("scheduledTime"))
    if start is None:
        start = datetime.combine(request.travel_date, time.fromisoformat(dep["scheduledTime"]), IST)
    if start.astimezone(IST).date() != request.travel_date:
        return None
    end = local_datetime(arr.get("scheduledTime"))
    if end and end <= start:
        return None
    raw_arrival = arr.get("scheduledTime")
    local_arrival = time.fromisoformat(raw_arrival).isoformat(timespec="minutes") if raw_arrival and not end else None
    return TravelCard(service_number=number, name=(row.get("airline") or {}).get("name"),
                      origin=request.origin, destination=request.destination, departure=start, arrival=end,
                      duration_minutes=int((end-start).total_seconds()/60) if end else None,
                      arrival_local_time=local_arrival, passengers=request.passengers,
                      requested_class=request.travel_class)


def rail_card(row, request, registry):
    train, dep, arr = row["train"], row["from"], row["to"]
    if (dep["code"], arr["code"]) != (registry.public_code(request.origin), registry.public_code(request.destination)):
        return None
    if request.train_number and train["number"] != request.train_number:
        return None
    departure = datetime.combine(request.travel_date, time.fromisoformat(dep["departure"]), IST)
    arrival_date = request.travel_date + timedelta(days=arr["day"]-dep["day"])
    arrival = datetime.combine(arrival_date, time.fromisoformat(arr["arrival"]), IST)
    if arrival <= departure:
        return None
    return TravelCard(service_number=train["number"], name=train["name"],
                      origin=request.origin, destination=request.destination,
                      origin_name=dep.get("name"), destination_name=arr.get("name"),
                      origin_code=dep["code"], destination_code=arr["code"],
                      origin_city=dep.get("city"), destination_city=arr.get("city"),
                      departure=departure, arrival=arrival, duration_minutes=int((arrival-departure).total_seconds()/60),
                      passengers=request.passengers, requested_class=request.travel_class)


# Northern Railway notice 1523 and South Western Railway notice 1398.
GOA_EXPRESS_CUTOVER = date(2027, 1, 1)


def collapse_goa_express(cards, boarding_days):
    """Use the published number for the service's origin date when both aliases agree."""
    for (number, departure), old in tuple(cards.items()):
        if number != "12779":
            continue
        new_key = "17379", departure
        new = cards.get(new_key)
        day = boarding_days.get((number, departure))
        if (not new or not isinstance(day, int) or day < 1 or boarding_days.get(new_key) != day
                or (old.origin, old.destination, old.arrival) != (new.origin, new.destination, new.arrival)):
            continue
        start_date = departure.astimezone(IST).date() - timedelta(days=day-1)
        winner, alias = (new, old) if start_date >= GOA_EXPRESS_CUTOVER else (old, new)
        winner.provider_aliases.append(alias.service_number)
        del cards[alias.service_number, departure]


def timed_match(card, request):
    for field in ("departure", "arrival"):
        preference = getattr(request, field+"_time")
        scheduled = getattr(card, field)
        if preference and (not scheduled or not MockTravel.matches_preference(
                scheduled.astimezone(IST).time(), preference, getattr(request, field+"_relation"))):
            return False
    return True


class LiveProviders:
    """A single HTTP session, shared across rooms, with no mock fallback."""
    def __init__(self, registry, aviation_key, rail_key):
        self.registry, self.air_key, self.rail_key = registry, aviation_key, rail_key
        self.http = None

    async def close(self):
        if self.http:
            await self.http.close()
            self.http = None

    def failure(self, request, code, attempts):
        provider = "aviationstack" if request.tool == "search_flights" or request.mode == "air" else "railradar"
        return ToolResult(tool=request.tool, simulated=False, error=code, attempts=attempts,
                          source=TravelSource(provider=provider, data_type="unavailable",
                                              retrieved_at=datetime.now(timezone.utc)))

    async def execute(self, request, now):
        aviation = request.tool == "search_flights" or request.mode == "air"
        provider = "aviationstack" if aviation else "railradar"
        source = TravelSource(provider=provider, data_type="unavailable", retrieved_at=datetime.now(timezone.utc))
        result = ToolResult(tool=request.tool, simulated=False, source=source)
        second_page_error = None
        try:
            if request.return_date or request.tool not in ("search_flights", "search_trains", "get_train_running_status"):
                raise ToolFailure("unsupported_feature")
            if self.http is None:
                self.http = ClientSession(timeout=ClientTimeout(total=5), trust_env=False)
            if aviation:
                client = JsonProvider(self.http, self.air_key, "api.aviationstack.com", access_parameter=True)
                dep, arr = (self.registry.public_code(value) for value in (request.origin, request.destination))
                future = request.travel_date > now.date()
                endpoint = "flightsFuture" if future else "flights"
                filters = (dict(iataCode=dep, type="departure", date=request.travel_date.isoformat(), limit=100)
                           if future else dict(dep_iata=dep, arr_iata=arr, limit=25))
                try:
                    payload = await client.get(endpoint, filters)
                except ToolFailure as exc:
                    if future and exc.code == "subscription_restricted":
                        raise ToolFailure("unsupported_future") from None
                    raise
                rows = payload["data"]
                if not isinstance(rows, list):
                    raise ToolFailure("malformed_response")
                pagination = payload.get("pagination") or {}
                total = pagination.get("total")
                limit = pagination.get("limit", filters["limit"])
                if type(total) is int and total > len(rows):
                    source.coverage_limited = True
                    iata_key = "iataCode" if future else "iata"
                    matching = sum(isinstance(row, dict) and isinstance(row.get("arrival"), dict)
                                   and row["arrival"].get(iata_key) == arr for row in rows)
                    if not future and matching < 3 and type(limit) is int and limit > 0:
                        try:
                            second = (await client.get(endpoint, filters | {"offset": limit}))["data"]
                            if not isinstance(second, list):
                                raise ToolFailure("malformed_response")
                            rows = rows + second
                            source.coverage_limited = total > len(rows)
                        except ToolFailure as exc:
                            second_page_error = exc.code
                convert = future_card if future else flight_card
                source.data_type = "flight_schedule" if future else "flight_tracking"
            else:
                client = JsonProvider(self.http, self.rail_key, "api.railradar.in")
                if request.tool == "get_train_running_status":
                    data = (await client.get(f"trains/{request.train_number}/live"))["data"]
                    delay, number = data.get("delayMinutes"), data.get("trainNumber")
                    updated = timestamp(data.get("lastUpdatedAt"))
                    if number != request.train_number or type(delay) is not int:
                        raise ToolFailure("malformed_response")
                    if updated is None:
                        raise ToolFailure("no_availability")
                    source.data_type = "rail_running_status"
                    result.detail = RunningStatus(train_number=number, delay_minutes=delay, last_reported_at=updated)
                    return result
                origin, destination = (self.registry.public_code(value) for value in (request.origin, request.destination))
                payload = await client.get(f"trains/between/{origin}/{destination}", {"date": request.travel_date.isoformat()})
                rows = payload["data"]["trains"]
                convert = lambda row, req: rail_card(row, req, self.registry)
                source.data_type = "rail_schedule"
            if not isinstance(rows, list):
                raise ToolFailure("malformed_response")
            cards = {}
            boarding_days = {}
            malformed = 0
            for row in rows:
                try:
                    card = convert(row, request)
                except (KeyError, TypeError, ValueError, ValidationError):
                    malformed += 1
                    continue
                if card:
                    for side in ("origin", "destination"):
                        entity = self.registry.entities[getattr(card, side)]
                        if not getattr(card, side+"_name"):
                            setattr(card, side+"_name", entity.name)
                        city = self.registry.entities.get("city:"+entity.city)
                        if city and not getattr(card, side+"_city"):
                            setattr(card, side+"_city", city.name)
                    key = card.service_number, card.departure
                    cards.setdefault(key, card)
                    if source.data_type == "rail_schedule" and card.service_number in {"12779", "17379"}:
                        boarding_days.setdefault(key, row["from"]["day"])
            if boarding_days:
                collapse_goa_express(cards, boarding_days)
            if rows and malformed == len(rows):
                raise ToolFailure("malformed_response")
            if not cards:
                raise ToolFailure(second_page_error or "no_availability")
            matches = [card for card in cards.values() if timed_match(card, request)]
            if not matches:
                raise ToolFailure("no_matching_time")
            if source.data_type == "rail_schedule" and request.travel_class:
                code = {"3ac": "3A", "2ac": "2A", "sleeper": "SL"}.get(request.travel_class)
                if not code:
                    raise ToolFailure("class_unverified")
                verified = []
                unchecked = False
                metadata_by_service = {
                    str(row["train"].get("number")): row["train"]
                    for row in rows if isinstance(row, dict) and isinstance(row.get("train"), dict)
                }
                detail_budget = 3
                matches.sort(key=lambda card: card.departure or datetime.max.replace(tzinfo=timezone.utc))
                for card in matches:
                    train = metadata_by_service.get(card.service_number, {})
                    classes = train.get("availableClasses", train.get("classes"))
                    if classes is None and detail_budget and re.fullmatch(r"[0-9]{5}", card.service_number):
                        detail_budget -= 1
                        try:
                            detail = (await client.get(f"trains/{card.service_number}"))["data"]
                            metadata = detail.get("train", {})
                            classes = metadata.get("availableClasses", metadata.get("classes"))
                        except (ToolFailure, AttributeError, KeyError, TypeError):
                            unchecked = True
                    if not isinstance(classes, list) or not all(isinstance(item, str) for item in classes):
                        unchecked = True
                    elif code in classes:
                        card.confirmed_class = code
                        verified.append(card)
                if not verified:
                    raise ToolFailure("class_unverified" if unchecked else "no_matching_class")
                matches = verified
                source.coverage_limited |= unchecked
            source.coverage_limited |= len(matches) > 12 or bool(malformed)
            result.cards = sorted(matches, key=lambda card: card.departure or datetime.max.replace(tzinfo=timezone.utc))[:12]
            return result
        except ToolFailure as exc:
            result.error = exc.code
            return result
        except (KeyError, TypeError, ValueError, ValidationError, AttributeError):
            result.error = "malformed_response"
            return result
