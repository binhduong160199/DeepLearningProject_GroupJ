"""Hotel catalog loader, fee normalization, check-in cutoff resolution, and filtering."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from app.contracts import (
    Adults,
    Contract,
    HotelOffer,
    Money,
    PriceLine,
    Repair,
    SourceRef,
    Text,
    TripRequest,
)
from app.telemetry import observe

MAX_HOTEL_OFFERS = 3
DEFAULT_CATALOG_DIR = Path(__file__).resolve().parents[2] / "data" / "hotels"
DEFAULT_FIXTURE_CLOCK = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

hotel_fields = {
    "destination_city_id": {"type": "string"},
    "check_in_date": {"type": "string"},
    "check_out_date": {"type": "string"},
    "adults": {"type": "integer"},
    "hotel_requirements": {"type": "array", "items": {"type": "string"}},
}

HOTEL_TOOL = {
    "type": "function",
    "name": "search_hotels",
    "description": "Search hotels matching city, stay dates, party size, and amenity requirements.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": hotel_fields,
        "required": list(hotel_fields),
        "additionalProperties": False,
    },
}


class HotelToolValidationError(ValueError):
    """Raised when hotel tool arguments fail strict local or trip-agreement validation."""


def _parse_strict_iso_date(value: Any) -> date:
    if isinstance(value, datetime):
        raise ValueError("Expected YYYY-MM-DD calendar date, not datetime.")
    if isinstance(value, date):
        return value
    if type(value) is not str or not _ISO_DATE_RE.match(value):
        raise ValueError("Date must be a YYYY-MM-DD string.")
    return date.fromisoformat(value)


StrictIsoDate = Annotated[date, BeforeValidator(_parse_strict_iso_date)]


class HotelSearchArgs(BaseModel):
    """Strict local model for search_hotels tool calls."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    destination_city_id: Text
    check_in_date: StrictIsoDate
    check_out_date: StrictIsoDate
    adults: Adults
    hotel_requirements: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def check_dates(self) -> HotelSearchArgs:
        if self.check_out_date <= self.check_in_date:
            raise ValueError("Check-out date must be after check-in date.")
        return self


class CatalogFee(Contract):
    fee_id: Text
    basis: Literal["per_stay", "per_night", "per_traveler"]
    amount_minor: Money | None
    unknown_reason: Text | None = None


class CatalogHotelRecord(Contract):
    hotel_id: Text
    name: Text
    hotel_area: Text
    capacity: Adults
    available_from: date
    available_to: date
    nightly_rate_minor: Money
    nightly_overrides: dict[date, Money] = Field(default_factory=dict)
    check_in_policy: Text
    latest_check_in_local_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    cutoff_next_day: bool = False
    amenities: tuple[Text, ...] = ()
    mandatory_fees: tuple[CatalogFee, ...] = ()


class DestinationHotelCatalog(Contract):
    destination_city_id: Text
    timezone: Text
    currency: Literal["EUR"] = "EUR"
    catalog_reference: Text
    hotels: tuple[CatalogHotelRecord, ...]


HotelSearchStatus = Literal[
    "ok",
    "no_offers",
    "outside_catalog_coverage",
    "unsupported_destination",
    "invalid_request",
    "unavailable",
]


class HotelSearchResult(Contract):
    status: HotelSearchStatus
    offers: tuple[HotelOffer, ...] = ()
    detail: Text | None = None
    provider_mode: Literal["catalog", "postgres"] = "catalog"


def resolve_check_in_cutoff(
    check_in_date: date,
    local_time_hhmm: str,
    destination_tz: str,
    *,
    cutoff_next_day: bool = False,
) -> datetime:
    """Resolve a hotel check-in cutoff in destination timezone, using next calendar date if after midnight."""
    hour_str, minute_str = local_time_hhmm.split(":")
    cutoff_date = check_in_date + timedelta(days=1) if cutoff_next_day else check_in_date
    return datetime.combine(
        cutoff_date,
        time(int(hour_str), int(minute_str)),
        tzinfo=ZoneInfo(destination_tz),
    )


def load_hotel_catalog(
    destination_city_id: str,
    *,
    catalog_dir: Path | None = None,
) -> DestinationHotelCatalog | None:
    """Load the JSON hotel catalog for a destination city."""
    base_dir = catalog_dir if catalog_dir is not None else DEFAULT_CATALOG_DIR
    city_slug = destination_city_id.strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]+", city_slug):
        return None
    path = base_dir / f"{city_slug}.json"
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return DestinationHotelCatalog.model_validate(raw)


def _stay_nights(check_in_date: date, check_out_date: date) -> tuple[date, ...]:
    count = (check_out_date - check_in_date).days
    return tuple(check_in_date + timedelta(days=offset) for offset in range(count))


def _resolve_hotel_offer(
    record: CatalogHotelRecord,
    *,
    catalog: DestinationHotelCatalog,
    check_in_date: date,
    check_out_date: date,
    adults: int,
    retrieved_at: datetime,
) -> HotelOffer | None:
    """Build a normalized HotelOffer if every night of the stay falls inside catalog coverage."""
    nights = _stay_nights(check_in_date, check_out_date)
    if not nights:
        return None
    if any(night < record.available_from or night > record.available_to for night in nights):
        return None

    source = SourceRef(
        kind="catalog",
        reference=f"{catalog.catalog_reference}:{record.hotel_id}",
        retrieved_at=retrieved_at,
    )

    room_total = sum(
        record.nightly_overrides.get(night, record.nightly_rate_minor) for night in nights
    )
    price_lines: list[PriceLine] = [
        PriceLine(
            line_id=f"{record.hotel_id}:room",
            category="hotel",
            amount_minor=room_total,
            source=source,
        )
    ]

    night_count = len(nights)
    for fee in record.mandatory_fees:
        if fee.amount_minor is None:
            fee_amount = None
        elif fee.basis == "per_stay":
            fee_amount = fee.amount_minor
        elif fee.basis == "per_night":
            fee_amount = fee.amount_minor * night_count
        elif fee.basis == "per_traveler":
            fee_amount = fee.amount_minor * adults
        else:
            raise ValueError(f"Unsupported hotel fee basis: {fee.basis}")

        price_lines.append(
            PriceLine(
                line_id=f"{record.hotel_id}:fee:{fee.fee_id}",
                category="hotel_fee",
                amount_minor=fee_amount,
                source=source,
                unknown_reason=fee.unknown_reason if fee_amount is None else None,
            )
        )

    latest_check_in = resolve_check_in_cutoff(
        check_in_date,
        record.latest_check_in_local_time,
        catalog.timezone,
        cutoff_next_day=record.cutoff_next_day,
    )

    return HotelOffer(
        hotel_id=record.hotel_id,
        hotel_area=record.hotel_area,
        check_in_date=check_in_date,
        check_out_date=check_out_date,
        latest_check_in_at=latest_check_in,
        capacity=record.capacity,
        amenities=record.amenities,
        price_lines=tuple(price_lines),
        source=source,
        currency=catalog.currency,
        check_in_policy=record.check_in_policy,
    )


def _hotel_cost_summary(offer: HotelOffer) -> tuple[bool, int]:
    subtotal = sum(line.amount_minor for line in offer.price_lines if line.amount_minor is not None)
    complete = all(line.amount_minor is not None for line in offer.price_lines)
    return complete, subtotal


def parse_hotel_tool_args(
    raw_args: HotelSearchArgs | dict[str, Any] | str,
    *,
    active_request: TripRequest | None = None,
) -> HotelSearchArgs:
    """Strictly parse and validate search_hotels arguments."""
    if isinstance(raw_args, HotelSearchArgs):
        parsed = raw_args
    elif isinstance(raw_args, str):
        try:
            decoded = json.loads(raw_args)
        except json.JSONDecodeError as error:
            raise HotelToolValidationError("Hotel tool arguments must be valid JSON.") from error
        if not isinstance(decoded, dict):
            raise HotelToolValidationError("Hotel tool arguments must be a JSON object.")
        try:
            parsed = HotelSearchArgs.model_validate(decoded)
        except ValidationError as error:
            raise HotelToolValidationError(str(error)) from error
    elif isinstance(raw_args, dict):
        try:
            parsed = HotelSearchArgs.model_validate(raw_args)
        except ValidationError as error:
            raise HotelToolValidationError(str(error)) from error
    else:
        raise HotelToolValidationError("Unsupported argument type for search_hotels.")

    if active_request is not None:
        mismatches = []
        if parsed.destination_city_id != active_request.destination_city_id:
            mismatches.append("destination_city_id")
        if parsed.check_in_date != active_request.outbound_date:
            mismatches.append("check_in_date")
        if parsed.check_out_date != active_request.return_date:
            mismatches.append("check_out_date")
        if parsed.adults != active_request.adults:
            mismatches.append("adults")
        if set(parsed.hotel_requirements) != set(active_request.hotel_requirements):
            mismatches.append("hotel_requirements")
        if mismatches:
            raise HotelToolValidationError(
                f"Hotel tool arguments disagree with active trip on: {', '.join(mismatches)}."
            )
    return parsed


def search_hotels(
    request: TripRequest | HotelSearchArgs,
    *,
    catalog_dir: Path | None = None,
    repair_hint: Repair | None = None,
    now: datetime | None = None,
    limit: int = MAX_HOTEL_OFFERS,
) -> HotelSearchResult:
    """Filter catalog hotels by dates, occupancy, amenities, and check-in policy, then shortlist."""
    with observe("tool.search_hotels") as span:
        span.set_attribute("travel.provider.mode", "catalog")
        if isinstance(request, TripRequest):
            city_id = request.destination_city_id
            check_in_date = request.outbound_date
            check_out_date = request.return_date
            adults = request.adults
            requirements = set(request.hotel_requirements)
        else:
            city_id = request.destination_city_id
            check_in_date = request.check_in_date
            check_out_date = request.check_out_date
            adults = request.adults
            requirements = set(request.hotel_requirements)

        catalog = load_hotel_catalog(city_id, catalog_dir=catalog_dir)
        if catalog is None:
            span.set_attribute("travel.tool.outcome", "unsupported_destination")
            return HotelSearchResult(
                status="unsupported_destination",
                detail=f"No hotel catalog configured for destination {city_id!r}.",
            )

        retrieved_at = now if now is not None else DEFAULT_FIXTURE_CLOCK

        covered_offers: list[HotelOffer] = []
        for record in catalog.hotels:
            offer = _resolve_hotel_offer(
                record,
                catalog=catalog,
                check_in_date=check_in_date,
                check_out_date=check_out_date,
                adults=adults,
                retrieved_at=retrieved_at,
            )
            if offer is not None:
                covered_offers.append(offer)

        if not covered_offers:
            span.set_attribute("travel.tool.outcome", "outside_catalog_coverage")
            return HotelSearchResult(
                status="outside_catalog_coverage",
                detail=f"Stay {check_in_date} to {check_out_date} is outside hotel catalog coverage.",
            )

        eligible: list[HotelOffer] = []
        for offer in covered_offers:
            if offer.capacity < adults:
                continue
            amenity_set = set(offer.amenities)
            if requirements and not requirements.issubset(amenity_set):
                continue
            if repair_hint == "late_check_in":
                has_late = (
                    "late_check_in" in amenity_set
                    or "24h_reception" in amenity_set
                    or offer.latest_check_in_at.date() > check_in_date
                )
                if not has_late:
                    continue
            eligible.append(offer)

        if not eligible:
            span.set_attribute("travel.tool.outcome", "no_offers")
            return HotelSearchResult(
                status="no_offers",
                detail="No catalog hotels satisfy room capacity and amenity requirements.",
            )

        eligible.sort(
            key=lambda offer: (
                0 if _hotel_cost_summary(offer)[0] else 1,
                _hotel_cost_summary(offer)[1],
                offer.hotel_id,
            )
        )
        shortlisted = tuple(eligible[:limit])
        span.set_attribute("travel.tool.outcome", "ok")
        span.set_attribute("travel.tool.offer_count", len(shortlisted))
        return HotelSearchResult(status="ok", offers=shortlisted)
