"""Offline cross-check for the dated group fixtures until Member 4 is available."""
from datetime import timedelta, timezone
from importlib import import_module
from importlib.util import find_spec

from app.contracts import CandidateVerdict, ValidationResult
from app.providers.fixture_flights import DEFAULT_FIXTURE_CLOCK
from app.tools.transfers import load_catalog


def team_validator():
    for module, name in (("app.agents.validator", "validate"),
                         ("app.agents.validator", "validate_itinerary"),
                         ("app.tools.validate_itinerary", "validate_itinerary")):
        if find_spec(module) is not None:
            handler = getattr(import_module(module), name, None)
            if callable(handler):
                return handler
    return None


def validate_fixtures(request, search, plans):
    """Check all submitted combinations using the group's frozen fixture clock."""
    tags = dict(request_id=request.request_id, revision=request.revision)
    for record in (search, *plans):
        if any(getattr(record, key) != value for key, value in tags.items()):
            raise ValueError("Stale handoff")
    flights = {f.flight_id: f for f in search.flights}
    hotels = {h.hotel_id: h for h in search.hotels}
    pairs = {(f, h) for f in flights for h in hotels}
    if len(plans) != len(pairs) or {(p.flight_id, p.hotel_id) for p in plans} != pairs:
        raise ValueError("Incomplete or duplicate pairs")
    city = load_catalog(request.destination_city_id, "destinations")
    verdicts, passing = [], []
    for plan in plans:
        pair = plan.flight_id, plan.hotel_id
        flight, hotel = flights[pair[0]], hotels[pair[1]]
        if flight.source.kind != "fixture":
            raise ValueError("Fixture checks require an offline flight provider")
        errors, gaps = [], []
        for reason in plan.reason_codes:
            (gaps if reason in {"missing_schedule", "stale_schedule", "unknown_hotel_area"}
             else errors).append(reason)
        if hotel.capacity < request.adults:
            errors.append("insufficient_hotel_capacity")
        if (hotel.check_in_date, hotel.check_out_date) != (request.outbound_date, request.return_date):
            errors.append("hotel_date_mismatch")
        start = flight.outbound[-1].arrival_at.astimezone(timezone.utc)
        end = flight.inbound[0].departure_at.astimezone(timezone.utc)
        routes = [plan.inbound, plan.outbound]
        lines = [*flight.price_lines, *hotel.price_lines]
        for leg in routes:
            if not leg:
                gaps.append("missing_transfer")
                continue
            lines.extend(leg.price_lines)
            if not leg.ready_at <= leg.departure_at <= leg.arrival_at:
                errors.append("invalid_transfer_time")
            if leg.mode == "taxi" and request.transport_preference == "public_only":
                errors.append("public_only")
        if plan.inbound:
            if plan.inbound.ready_at < start + timedelta(minutes=city["arrival_buffer_minutes"]):
                errors.append("missed_transfer")
            if plan.inbound.arrival_at > hotel.latest_check_in_at:
                errors.append("missed_check_in")
        if plan.outbound and plan.outbound.arrival_at > end - timedelta(minutes=city["departure_buffer_minutes"]):
            errors.append("missed_return")
        for source in (flight.source, hotel.source, *(line.source for line in lines)):
            if source.expires_at and source.expires_at <= DEFAULT_FIXTURE_CLOCK:
                errors.append("expired_offer")
        unique = {}
        for line in lines:
            if line.line_id in unique and unique[line.line_id] != line:
                gaps.append("conflicting_price")
            unique.setdefault(line.line_id, line)
        required = {"flight", "hotel", "inbound", "outbound"}
        if request.carry_on_per_person:
            required.add("baggage")
        if not required.issubset({line.category for line in unique.values()}):
            gaps.append("missing_price")
        if any(line.amount_minor is None for line in lines):
            gaps.append("unknown_required_fee")
        subtotal = sum(line.amount_minor or 0 for line in unique.values())
        subtotal += request.food_activity_allowance_minor or 0
        if subtotal > request.max_total_minor:
            errors.append("over_budget")
        status = "infeasible" if errors else "incomplete" if gaps else "verified"
        if status == "verified":
            penalty = request.transport_preference == "public_preferred" and any(
                leg.mode == "taxi" for leg in routes)
            passing.append((penalty, subtotal, pair))
        verdicts.append(CandidateVerdict(
            flight_id=pair[0], hotel_id=pair[1], status=status,
            known_subtotal_minor=subtotal, total_minor=None if gaps else subtotal,
            reason_codes=tuple(dict.fromkeys(errors + gaps)),
        ))
    passing.sort()
    return ValidationResult(**tags, verdicts=tuple(verdicts),
        recommended=passing[0][2] if passing else None,
        backup=passing[1][2] if len(passing) > 1 else None)
