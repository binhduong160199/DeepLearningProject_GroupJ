"""Offline adapters illustrating the signatures Members 2–4 will implement."""

from datetime import datetime, time, timezone

from app.contracts import (
    CandidateVerdict, FlightOffer, FlightSegment, HotelOffer, LocalPlan,
    PriceLine, Repair, SearchResult, SourceRef, TransferPlan, TripRequest,
    ValidationResult,
)

DESTINATIONS = {"lisbon": {"LIS"}}
ORIGINS = {"LHR"}
SOURCE = SourceRef(
    kind="fixture", reference="member-1-demo",
    retrieved_at=datetime(2027, 3, 1, 12, tzinfo=timezone.utc),
)

DEMO_REQUEST = {
    "origin_iata": "LHR", "destination_iata": "LIS", "destination_city_id": "lisbon",
    "outbound_date": "2027-03-10", "return_date": "2027-03-13",
    "adults": 2, "max_total_minor": 75000, "carry_on_per_person": 1,
}


def tags(request):
    return {"request_id": request.request_id, "revision": request.revision}


def price(category, amount):
    return PriceLine(line_id=category, category=category, amount_minor=amount, source=SOURCE)


def search(request: TripRequest, repair: Repair | None) -> SearchResult:
    if (
        (request.origin_iata, request.destination_iata, request.adults) != ("LHR", "LIS", 2)
        or request.outbound_date.isoformat() != DEMO_REQUEST["outbound_date"]
        or request.return_date.isoformat() != DEMO_REQUEST["return_date"]
        or request.carry_on_per_person > 1
        or request.hotel_requirements
    ):
        return SearchResult(**tags(request), statuses={"fixture": "unsupported_request"})

    earlier = repair == "earlier_arrival"
    arrive_hour = 20 if earlier else 21
    departure = datetime.combine(request.outbound_date, time(arrive_hour - 3, 40), timezone.utc)
    arrival = departure.replace(hour=arrive_hour)
    inbound = datetime.combine(request.return_date, time(16), timezone.utc)
    flight = FlightOffer(
        flight_id="B" if earlier else "A",
        outbound=(FlightSegment(origin_iata="LHR", destination_iata="LIS",
                                departure_at=departure, arrival_at=arrival),),
        inbound=(FlightSegment(origin_iata="LIS", destination_iata="LHR",
                               departure_at=inbound, arrival_at=inbound.replace(hour=19)),),
        price_lines=(price("flight", 34000 if earlier else 30000),
                     price("baggage", 0 if earlier or not request.carry_on_per_person else 8000)),
        source=SOURCE,
    )
    hotel = HotelOffer(
        hotel_id="H1", hotel_area="center", check_in_date=request.outbound_date,
        check_out_date=request.return_date, capacity=2,
        latest_check_in_at=arrival.replace(hour=23, minute=30),
        price_lines=(price("hotel", 30000),), source=SOURCE,
    )
    return SearchResult(**tags(request), flights=(flight,), hotels=(hotel,))


def local(request: TripRequest, result: SearchResult) -> tuple[LocalPlan, ...]:
    if not result.flights:
        return ()
    flight = result.flights[0]
    hotel = result.hotels[0]
    arrival = flight.outbound[-1].arrival_at
    if flight.flight_id == "A" and request.transport_preference == "public_only":
        return (LocalPlan(**tags(request), flight_id=flight.flight_id, hotel_id=hotel.hotel_id,
                          reason_codes=("missed_transfer",)),)
    earlier = flight.flight_id == "B"
    ready = arrival.replace(hour=arrival.hour + 1, minute=25)
    inbound = TransferPlan(
        mode="rail" if earlier else "taxi",
        ready_at=ready, departure_at=ready.replace(minute=35),
        arrival_at=ready.replace(hour=ready.hour + 1, minute=0),
        price_lines=(price("inbound", 2000 if earlier else 7000),),
    )
    return_day = flight.inbound[0].departure_at
    outbound = TransferPlan(
        mode="rail", ready_at=return_day.replace(hour=12),
        departure_at=return_day.replace(hour=12, minute=30),
        arrival_at=return_day.replace(hour=13), price_lines=(price("outbound", 2000),),
    )
    return (LocalPlan(**tags(request), flight_id=flight.flight_id, hotel_id=hotel.hotel_id,
                      inbound=inbound, outbound=outbound),)


def validate(
    request: TripRequest, result: SearchResult, plans: tuple[LocalPlan, ...]
) -> ValidationResult:
    """Fixture verdicts demonstrate the coordinator's repair, not the team validator."""
    if not plans:
        return ValidationResult(**tags(request))
    plan = plans[0]
    pair = (plan.flight_id, plan.hotel_id)
    if plan.inbound is None:
        return ValidationResult(
            **tags(request), repair_hint="earlier_arrival",
            verdicts=(CandidateVerdict(flight_id=pair[0], hotel_id=pair[1], status="incomplete",
                                       known_subtotal_minor=0, total_minor=None,
                                       reason_codes=plan.reason_codes),),
        )
    lines = (*result.flights[0].price_lines, *result.hotels[0].price_lines,
             *plan.inbound.price_lines, *plan.outbound.price_lines)
    total = sum(line.amount_minor for line in lines) + (request.food_activity_allowance_minor or 0)
    fits = total <= request.max_total_minor
    return ValidationResult(
        **tags(request), recommended=pair if fits else None,
        repair_hint="earlier_arrival" if pair[0] == "A" and not fits else None,
        verdicts=(CandidateVerdict(flight_id=pair[0], hotel_id=pair[1],
                                   status="verified" if fits else "infeasible",
                                   known_subtotal_minor=total, total_minor=total,
                                   reason_codes=() if fits else ("over_budget",)),),
    )
