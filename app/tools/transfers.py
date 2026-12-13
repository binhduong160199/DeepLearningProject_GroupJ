"""Airport transfer planning for the Local Logistics Agent."""

import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from app.contracts import (
    PriceLine,
    SourceRef,
    TransferPlan,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


@lru_cache(maxsize=16)
def load_catalog(city_id: str, category: str) -> dict:
    """Load a supported local data catalog."""

    if city_id not in {"lisbon", "madrid"}:
        raise ValueError(f"Unsupported destination: {city_id}")

    if category not in {"destinations", "transfers"}:
        raise ValueError(f"Unsupported catalog: {category}")

    path = DATA_DIR / category / f"{city_id}.json"

    with path.open(encoding="utf-8-sig") as file:
        data = json.load(file)

    if data["destination_city_id"] != city_id:
        raise ValueError("Destination ID mismatch")

    return data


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

    if direction == "inbound":
        ready = flight_time + timedelta(
            minutes=destination["arrival_buffer_minutes"]
        )
        service_date = ready.date()
    else:
        target = flight_time - timedelta(
            minutes=destination["departure_buffer_minutes"]
        )
        service_date = target.date()

    if service_date.isoformat() not in schedule["service_dates"]:
        return None, "missing_schedule"

    departures = sorted(schedule["departures"])

    if direction == "outbound":
        departures.reverse()

    failure = "missed_transfer"

    for departure in departures:
        departure_time = datetime.combine(
            service_date,
            datetime.strptime(departure, "%H:%M").time(),
            tzinfo=tz,
        )

        if direction == "inbound":
            if departure_time < ready:
                continue

            arrival = departure_time + duration + walk

            if latest_check_in_at and arrival > latest_check_in_at:
                failure = "missed_check_in"
                continue

            ready_at = ready

        else:
            terminal_walk = timedelta(
                minutes=schedule.get("terminal_walk_minutes", 0)
            )

            arrival = departure_time + duration + terminal_walk

            if arrival > target:
                continue

            ready_at = departure_time - walk

        cost = schedule["price_per_person_minor"] * adults

        price = create_price_line(
            city_id,
            direction,
            schedule["mode"],
            cost,
            reference,
        )

        return TransferPlan(
            mode=schedule["mode"],
            ready_at=ready_at,
            departure_at=departure_time,
            arrival_at=arrival,
            price_lines=(price,),
        ), None

    # Respect mandatory public transport requirements.
    if transport_preference == "public_only":
        return None, failure

    # Try a priced taxi fallback.
    fallback = catalog["fallback"]

    if not fallback["available"]:
        return None, failure

    if adults > fallback["max_passengers"]:
        return None, "taxi_capacity_exceeded"

    taxi_duration = timedelta(
        minutes=fallback["duration_minutes"]
    )
    wait = timedelta(minutes=fallback["wait_minutes"])

    if direction == "inbound":
        ready_at = ready
        departure_time = ready_at + wait
        arrival = departure_time + taxi_duration

        if latest_check_in_at and arrival > latest_check_in_at:
            return None, "missed_check_in"

    else:
        arrival = target
        departure_time = target - taxi_duration
        ready_at = departure_time - wait

    price = create_price_line(
        city_id,
        direction,
        fallback["mode"],
        fallback["price_per_party_minor"],
        reference,
    )

    return TransferPlan(
        mode=fallback["mode"],
        ready_at=ready_at,
        departure_at=departure_time,
        arrival_at=arrival,
        price_lines=(price,),
    ), None
