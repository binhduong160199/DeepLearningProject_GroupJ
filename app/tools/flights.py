"""Strict flight search tool schema, validation, normalization helpers, and shortlisting."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timezone
from typing import Annotated, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from app.contracts import (
    Adults,
    Bags,
    Contract,
    FlightOffer,
    PriceLine,
    Repair,
    SourceRef,
    Text,
    TripRequest,
)
from app.telemetry import observe

MAX_FLIGHT_OFFERS = 3
EARLY_ARRIVAL_CUTOFF_LOCAL = time(21, 0)

SUPPORTED_ORIGINS: frozenset[str] = frozenset({"LHR", "LGW", "FRA", "CDG", "AMS"})
SUPPORTED_DESTINATIONS: dict[str, frozenset[str]] = {
    "lisbon": frozenset({"LIS"}),
    "madrid": frozenset({"MAD"}),
    "paris": frozenset({"CDG"}),
    "rome": frozenset({"FCO"}),
    "barcelona": frozenset({"BCN"}),
    "amsterdam": frozenset({"AMS"}),
    "berlin": frozenset({"BER"}),
    "vienna": frozenset({"VIE"}),
    "athens": frozenset({"ATH"}),
}
ALL_DESTINATION_AIRPORTS: frozenset[str] = frozenset(
    code for codes in SUPPORTED_DESTINATIONS.values() for code in codes
)

AIRPORT_TIMEZONES: dict[str, str] = {
    "LHR": "Europe/London",
    "LGW": "Europe/London",
    "LIS": "Europe/Lisbon",
    "MAD": "Europe/Madrid",
    "BCN": "Europe/Madrid",
    "FCO": "Europe/Rome",
    "FRA": "Europe/Berlin",
    "CDG": "Europe/Paris",
    "AMS": "Europe/Amsterdam",
    "BER": "Europe/Berlin",
    "VIE": "Europe/Vienna",
    "ATH": "Europe/Athens",
}

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

fields = {
    "origin_iata": {"type": "string"},
    "destination_iata": {"type": "string"},
    "outbound_date": {"type": "string"},
    "return_date": {"type": "string"},
    "adults": {"type": "integer"},
    "carry_on_per_person": {"type": "integer"},
    "cabin": {"type": "string", "enum": ["economy"]},
}

FLIGHT_TOOL = {
    "type": "function",
    "name": "search_flights",
    "description": "Search return economy flights for a complete trip.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    },
}


class FlightToolValidationError(ValueError):
    """Raised when flight tool arguments fail strict local or trip-agreement validation."""


class UnresolvedTimeError(ValueError):
    """Raised when a flight timestamp cannot be resolved to an offset-aware datetime."""


def _parse_strict_iso_date(value: Any) -> date:
    if isinstance(value, datetime):
        raise ValueError("Expected YYYY-MM-DD calendar date, not datetime.")
    if isinstance(value, date):
        return value
    if type(value) is not str or not _ISO_DATE_RE.match(value):
        raise ValueError("Date must be a YYYY-MM-DD string.")
    return date.fromisoformat(value)


StrictIsoDate = Annotated[date, BeforeValidator(_parse_strict_iso_date)]
StrictAirport = Annotated[str, Field(strict=True, pattern=r"^[A-Z]{3}$")]


class FlightSearchArgs(BaseModel):
    """Strict local model for validating emitted search_flights arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    origin_iata: StrictAirport
    destination_iata: StrictAirport
    outbound_date: StrictIsoDate
    return_date: StrictIsoDate
    adults: Adults
    carry_on_per_person: Bags
    cabin: Literal["economy"] = "economy"

    @model_validator(mode="after")
    def check_route_and_dates(self) -> FlightSearchArgs:
        if self.origin_iata == self.destination_iata:
            raise ValueError("Origin and destination airports must differ.")
        if self.return_date <= self.outbound_date:
            raise ValueError("Return date must be after the outbound date.")
        return self

    @classmethod
    def from_trip_request(cls, request: TripRequest) -> FlightSearchArgs:
        return cls(
            origin_iata=request.origin_iata,
            destination_iata=request.destination_iata,
            outbound_date=request.outbound_date,
            return_date=request.return_date,
            adults=request.adults,
            carry_on_per_person=request.carry_on_per_person,
            cabin="economy",
        )


FlightSearchStatus = Literal[
    "ok",
    "no_offers",
    "timeout",
    "provider_error",
    "invalid_request",
    "unsupported_currency",
    "expired_offers",
    "unavailable",
]


class FlightSearchResult(Contract):
    status: FlightSearchStatus
    offers: tuple[FlightOffer, ...] = ()
    detail: Text | None = None
    provider_mode: Literal["fixture", "sandbox"] = "fixture"


class FlightProvider(Protocol):
    mode: Literal["fixture", "sandbox"]

    def search(
        self, args: FlightSearchArgs, *, now: datetime | None = None
    ) -> FlightSearchResult: ...


def resolve_airport_datetime(
    raw: str,
    airport_iata: str,
    *,
    airport_timezones: dict[str, str] | None = None,
) -> datetime:
    """Parse an ISO timestamp and attach the airport IANA timezone if offset is omitted."""
    if not isinstance(raw, str) or not raw.strip():
        raise UnresolvedTimeError("Timestamp is empty.")
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise UnresolvedTimeError(f"Invalid ISO timestamp: {raw!r}") from error
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return parsed
    tz_map = airport_timezones if airport_timezones is not None else AIRPORT_TIMEZONES
    tz_name = tz_map.get(airport_iata)
    if not tz_name:
        raise UnresolvedTimeError(
            f"Timestamp omitted timezone offset and airport {airport_iata!r} has no configured timezone."
        )
    return parsed.replace(tzinfo=ZoneInfo(tz_name))


def build_baggage_price_line(
    flight_id: str,
    *,
    adults: int,
    requested_carry_on: int,
    included_carry_on: int | None,
    fee_per_traveler_minor: int | None,
    source: SourceRef,
    unknown_reason: str | None = None,
) -> PriceLine:
    """Construct the mandatory party baggage price line without double-multiplying travelers."""
    line_id = f"{flight_id}:baggage"
    if requested_carry_on == 0:
        return PriceLine(line_id=line_id, category="baggage", amount_minor=0, source=source)
    if included_carry_on is not None and included_carry_on >= requested_carry_on:
        return PriceLine(line_id=line_id, category="baggage", amount_minor=0, source=source)
    if included_carry_on is None or fee_per_traveler_minor is None:
        return PriceLine(
            line_id=line_id,
            category="baggage",
            amount_minor=None,
            source=source,
            unknown_reason=unknown_reason or "carrier_carry_on_fee_unknown",
        )
    extra_per_person = requested_carry_on - included_carry_on
    party_amount = fee_per_traveler_minor * extra_per_person * adults
    return PriceLine(line_id=line_id, category="baggage", amount_minor=party_amount, source=source)


def parse_flight_tool_args(
    raw_args: FlightSearchArgs | dict[str, Any] | str,
    *,
    allowed_origins: frozenset[str] | set[str] | None = SUPPORTED_ORIGINS,
    allowed_destinations: frozenset[str] | set[str] | None = ALL_DESTINATION_AIRPORTS,
    active_request: TripRequest | None = None,
) -> FlightSearchArgs:
    """Strictly parse and validate search_flights arguments before any provider call."""
    if isinstance(raw_args, FlightSearchArgs):
        parsed = raw_args
    elif isinstance(raw_args, str):
        try:
            decoded = json.loads(raw_args)
        except json.JSONDecodeError as error:
            raise FlightToolValidationError("Flight tool arguments must be valid JSON.") from error
        if not isinstance(decoded, dict):
            raise FlightToolValidationError("Flight tool arguments must be a JSON object.")
        try:
            parsed = FlightSearchArgs.model_validate(decoded)
        except ValidationError as error:
            raise FlightToolValidationError(str(error)) from error
    elif isinstance(raw_args, dict):
        try:
            parsed = FlightSearchArgs.model_validate(raw_args)
        except ValidationError as error:
            raise FlightToolValidationError(str(error)) from error
    else:
        raise FlightToolValidationError("Unsupported argument type for search_flights.")

    if allowed_origins is not None and parsed.origin_iata not in allowed_origins:
        raise FlightToolValidationError(
            f"Origin airport {parsed.origin_iata} is outside supported origins."
        )
    if allowed_destinations is not None and parsed.destination_iata not in allowed_destinations:
        raise FlightToolValidationError(
            f"Destination airport {parsed.destination_iata} is outside supported destinations."
        )

    if active_request is not None:
        mismatches = []
        for field_name in (
            "origin_iata",
            "destination_iata",
            "outbound_date",
            "return_date",
            "adults",
            "carry_on_per_person",
        ):
            if getattr(parsed, field_name) != getattr(active_request, field_name):
                mismatches.append(field_name)
        if mismatches:
            raise FlightToolValidationError(
                f"Flight tool arguments disagree with active trip on: {', '.join(mismatches)}."
            )

    return parsed


def offer_cost_summary(price_lines: tuple[PriceLine, ...]) -> tuple[bool, int]:
    """Return (is_complete, known_subtotal_minor) for a candidate's price lines."""
    subtotal = sum(line.amount_minor for line in price_lines if line.amount_minor is not None)
    complete = all(line.amount_minor is not None for line in price_lines)
    return complete, subtotal


def _is_early_arrival(offer: FlightOffer) -> bool:
    arrival = offer.outbound[-1].arrival_at
    return arrival.timetz().replace(tzinfo=None) < EARLY_ARRIVAL_CUTOFF_LOCAL


def shortlist_flights(
    offers: tuple[FlightOffer, ...] | list[FlightOffer],
    *,
    repair_hint: Repair | None = None,
    limit: int = MAX_FLIGHT_OFFERS,
) -> tuple[FlightOffer, ...]:
    """Rank offers by comparable known cost and stable ID, preserving an earlier arrival."""
    if not offers or limit <= 0:
        return ()

    candidates = list(offers)
    if repair_hint == "earlier_arrival":
        early = [offer for offer in candidates if _is_early_arrival(offer)]
        if early:
            candidates = early
        else:
            latest_arrival = max(offer.outbound[-1].arrival_at for offer in candidates)
            strictly_earlier = [
                offer for offer in candidates if offer.outbound[-1].arrival_at < latest_arrival
            ]
            if strictly_earlier:
                candidates = strictly_earlier

    def sort_key(offer: FlightOffer) -> tuple[int, int, datetime, str]:
        complete, subtotal = offer_cost_summary(offer.price_lines)
        return (0 if complete else 1, subtotal, offer.outbound[-1].arrival_at, offer.flight_id)

    ranked = sorted(candidates, key=sort_key)
    shortlisted = ranked[:limit]

    if len(ranked) > limit and not any(_is_early_arrival(offer) for offer in shortlisted):
        early_pool = [offer for offer in ranked[limit:] if _is_early_arrival(offer)]
        if early_pool:
            best_early = min(
                early_pool,
                key=lambda o: (
                    0 if offer_cost_summary(o.price_lines)[0] else 1,
                    o.outbound[-1].arrival_at,
                    offer_cost_summary(o.price_lines)[1],
                    o.flight_id,
                ),
            )
            shortlisted = [*shortlisted[:-1], best_early]
            shortlisted.sort(key=sort_key)

    return tuple(shortlisted)


def is_offer_expired(offer: FlightOffer, *, now: datetime | None = None) -> bool:
    """Return True if the offer has an expiry timestamp at or before `now`."""
    expires_at = offer.source.expires_at
    if expires_at is None:
        return False
    reference = now if now is not None else datetime.now(timezone.utc)
    return expires_at <= reference


def search_flights(
    args: FlightSearchArgs | dict[str, Any] | str,
    *,
    provider: FlightProvider | None = None,
    repair_hint: Repair | None = None,
    active_request: TripRequest | None = None,
    now: datetime | None = None,
    allowed_origins: frozenset[str] | set[str] | None = SUPPORTED_ORIGINS,
    allowed_destinations: frozenset[str] | set[str] | None = ALL_DESTINATION_AIRPORTS,
) -> FlightSearchResult:
    """Validate arguments strictly, query the flight provider, and return a shortlisted result."""
    with observe("tool.search_flights") as span:
        try:
            validated = parse_flight_tool_args(
                args,
                allowed_origins=allowed_origins,
                allowed_destinations=allowed_destinations,
                active_request=active_request,
            )
        except FlightToolValidationError as error:
            span.set_attribute("travel.tool.outcome", "invalid_request")
            return FlightSearchResult(
                status="invalid_request",
                detail=str(error),
                provider_mode=provider.mode if provider is not None else "fixture",
            )

        if provider is None:
            from app.providers.fixture_flights import FixtureFlightProvider

            provider = FixtureFlightProvider()

        span.set_attribute("travel.provider.mode", provider.mode)
        raw_result = provider.search(validated, now=now)
        shortlisted = shortlist_flights(raw_result.offers, repair_hint=repair_hint)
        status = raw_result.status
        if status == "ok" and not shortlisted:
            status = "no_offers"
        span.set_attribute("travel.tool.outcome", status)
        span.set_attribute("travel.tool.offer_count", len(shortlisted))
        return FlightSearchResult(
            status=status,
            offers=shortlisted,
            detail=raw_result.detail,
            provider_mode=raw_result.provider_mode,
        )
