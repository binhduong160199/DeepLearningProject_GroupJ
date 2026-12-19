"""Airport transfer planning for the Local Logistics Agent."""

import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import re
from pydantic import BaseModel, Field
from zoneinfo import ZoneInfo

from app.contracts import (
    PriceLine,
    SourceRef,
    TransferPlan,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


class Coordinates(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class Destination(BaseModel):
    destination_city_id: str
    city_name: str
    country: str
    country_code: str
    currency: str
    airport_codes: list[str] = Field(min_length=1)
    hotel_areas: list[str] = Field(min_length=1)
    timezone: str
    coordinates: Coordinates
    catalogs: dict[str, str]
    arrival_buffer_minutes: int = Field(ge=0)
    departure_buffer_minutes: int = Field(ge=0)


@lru_cache(maxsize=16)
def load_catalog(city_id: str, category: str) -> dict:
    """Load a supported local data catalog."""

    if not re.fullmatch(r"[a-z][a-z0-9_-]*", city_id) or not (DATA_DIR / "destinations" / f"{city_id}.json").is_file():
        raise ValueError(f"Unsupported destination: {city_id}")

    if category not in {"destinations", "transfers"}:
        raise ValueError(f"Unsupported catalog: {category}")

    path = DATA_DIR / category / f"{city_id}.json"

    with path.open(encoding="utf-8-sig") as file:
        data = json.load(file)

    if data["destination_city_id"] != city_id:
        raise ValueError("Destination ID mismatch")

    return Destination.model_validate(data).model_dump() if category == "destinations" else data


def create_price_line(
    city_id: str,
    direction: str,
    mode: str,
    amount_minor: int,
    reference: str,
) -> PriceLine:
    """Create a traceable transfer cost."""

    return PriceLine(
        line_id=f"{city_id}-{direction}-{mode}",
        category=direction,
        amount_minor=amount_minor,
        source=SourceRef(
            kind="fixture",
            reference=reference,
            retrieved_at=datetime.now(timezone.utc),
        ),
    )


def find_airport_transfer(
    city_id: str,
    hotel_area: str,
    flight_time: datetime,
    adults: int,
    direction: str,
    transport_preference: str = "any",
    latest_check_in_at: datetime | None = None,
) -> tuple[TransferPlan | None, str | None]:
    """Find a feasible scheduled transfer or taxi fallback."""

    if direction not in {"inbound", "outbound"}:
        raise ValueError("Invalid transfer direction")

    if flight_time.utcoffset() is None:
        raise ValueError("Timezone-aware flight time required")

    if adults < 1:
        raise ValueError("At least one adult is required")

    if latest_check_in_at is not None:
        if latest_check_in_at.utcoffset() is None:
            raise ValueError("Timezone-aware check-in time required")

    destination = load_catalog(city_id, "destinations")
    catalog = load_catalog(city_id, "transfers")

    tz = ZoneInfo(destination["timezone"])
    flight_time = flight_time.astimezone(tz)

    if hotel_area not in catalog["hotel_walk_minutes"]:
        return None, "unknown_hotel_area"

    schedule = catalog[direction]
    walk = timedelta(
        minutes=catalog["hotel_walk_minutes"][hotel_area]
    )
    duration = timedelta(minutes=schedule["duration_minutes"])
    reference = catalog["catalog_reference"]

    def shift(value, delta):
        return (value.astimezone(timezone.utc) + delta).astimezone(tz)

    arriving = direction == "inbound"
    airport = catalog["airport_code"]
    if airport not in destination["airport_codes"] or catalog["timezone"] != destination["timezone"]:
        raise ValueError("Invalid transfer catalog")
    origin, end = (airport, hotel_area) if arriving else (hotel_area, airport)
    offset = destination["arrival_buffer_minutes"] if arriving else -destination["departure_buffer_minutes"]
    anchor = shift(flight_time, timedelta(minutes=offset))
    day = anchor.date()
    if schedule.get("stale") or schedule.get("valid_until", "9999-12-31") < day.isoformat():
        return None, "stale_schedule"

    def make(mode, ready, depart, arrive, cost, reason=None):
        return TransferPlan(
            direction=direction, from_area=origin, to_area=end, mode=mode,
            origin_iata=airport if arriving else None,
            destination_iata=airport if not arriving else None,
            ready_at=ready, departure_at=depart, arrival_at=arrive,
            price_lines=(create_price_line(city_id, direction, mode, cost, reference),),
            fallback_reason=reason,
        )

    # Only use listed service dates. Hours 24..47 refer to the following day.
    slots = set()
    for delta in (-1, 0, 1):
        service = day + timedelta(days=delta)
        if service.isoformat() not in schedule["service_dates"]:
            continue
        for clock in schedule["departures"]:
            h, m = map(int, clock.split(":"))
            if not (0 <= h < 48 and 0 <= m < 60):
                raise ValueError("Invalid departure")
            slot = datetime.combine(service, datetime.min.time(), tzinfo=tz) + timedelta(hours=h, minutes=m)
            if slot.date() not in (day, day + timedelta(days=1 if arriving else -1)):
                continue
            # A local timestamp during a spring-forward gap does not exist.
            if datetime.fromtimestamp(slot.timestamp(), tz) == slot:
                slots.add(slot)
    covered = day.isoformat() in schedule["service_dates"] or any(t.date() == day for t in slots)
    if not covered:
        return None, "missing_schedule"

    failure = "missed_transfer"
    choices = []
    terminal_walk = timedelta(minutes=schedule.get("terminal_walk_minutes", 0))
    for depart in sorted(slots, reverse=not arriving):
        if arriving:
            if depart.timestamp() < anchor.timestamp():
                continue
            ready = anchor
            arrive = shift(depart, duration + walk)
            if latest_check_in_at and arrive.timestamp() > latest_check_in_at.timestamp():
                failure = "missed_check_in"
                continue
        else:
            arrive = shift(depart, duration + terminal_walk)
            if arrive.timestamp() > anchor.timestamp():
                continue
            ready = shift(depart, -walk)
        choices.append(make(schedule["mode"], ready, depart, arrive,
                            schedule["price_per_person_minor"] * adults))
        if len(choices) == 2:
            break

    taxi = catalog.get("fallback") or {}
    if transport_preference != "public_only" and taxi.get("available"):
        if adults > taxi["max_passengers"]:
            failure = "taxi_capacity_exceeded"
        else:
            ride = timedelta(minutes=taxi["duration_minutes"])
            wait = timedelta(minutes=taxi["wait_minutes"])
            depart = shift(anchor, wait if arriving else -ride)
            arrive = shift(depart, ride) if arriving else anchor
            ready = anchor if arriving else shift(depart, -wait)
            if arriving and latest_check_in_at and arrive.timestamp() > latest_check_in_at.timestamp():
                failure = "missed_check_in"
            else:
                backup = make(taxi["mode"], ready, depart, arrive, taxi["price_per_party_minor"],
                              None if choices else failure)
                choices[1:] = [backup]
    if not choices:
        return None, failure
    return choices[0].model_copy(update={"alternative": choices[1] if len(choices) > 1 else None}), None
