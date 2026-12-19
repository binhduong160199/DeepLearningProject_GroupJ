"""Deterministic feasibility checks for flight, hotel, and local-logistics handoffs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TypeAlias

from app.contracts import (
    CandidateVerdict,
    FlightOffer,
    HotelOffer,
    LocalPlan,
    PriceLine,
    Repair,
    SearchResult,
    SourceRef,
    TransferPlan,
    TripRequest,
    ValidationResult,
    VerifiedTiming,
)
from app.telemetry import observe
from app.tools.transfers import load_catalog

PriceAmounts: TypeAlias = list[int | None]
PUBLIC_MODES = frozenset(
    {"airport_bus", "bus", "metro", "rail", "tram", "walking", "public_transport"}
)
APPROVED_MODES = PUBLIC_MODES | frozenset({"rideshare", "shuttle", "taxi"})


def summarize_party_total(amounts: PriceAmounts) -> tuple[int, int | None]:
    """Sum whole-party integer cents, preserving an unknown complete total."""
    subtotal = sum(amount for amount in amounts if amount is not None)
    if any(amount is None for amount in amounts):
        return subtotal, None
    return subtotal, subtotal


def _expired(source: SourceRef, now: datetime) -> bool:
    return source.expires_at is not None and source.expires_at <= now


def _append_reason(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def _deduplicate_lines(
    lines: tuple[PriceLine, ...], reasons: list[str]
) -> tuple[PriceLine, ...]:
    unique: dict[str, PriceLine] = {}
    for line in lines:
        previous = unique.get(line.line_id)
        if previous is None:
            unique[line.line_id] = line
        elif previous != line:
            _append_reason(reasons, "duplicate_price_line")
    return tuple(unique.values())


def _airport_endpoint(transfer: TransferPlan, direction: str) -> str | None:
    if transfer.direction is not None and transfer.direction != direction:
        return None
    if direction == "inbound":
        return transfer.origin_iata or transfer.from_area
    return transfer.destination_iata or transfer.to_area


def _timings(
    request: TripRequest,
    flight: FlightOffer | None,
    plan: LocalPlan,
    hotel: HotelOffer | None,
    reasons: list[str],
    arrival_buffer: timedelta,
    departure_buffer: timedelta,
) -> tuple[VerifiedTiming, ...]:
    result: list[VerifiedTiming] = []
    inbound_flight_arrival = flight.outbound[-1].arrival_at if flight and flight.outbound else None
    return_flight_departure = flight.inbound[0].departure_at if flight and flight.inbound else None

    inbound = plan.inbound
    if inbound is None:
        _append_reason(reasons, "missing_source_data")
    else:
        if _airport_endpoint(inbound, "inbound") != request.destination_iata:
            _append_reason(reasons, "missing_source_data")
        if inbound_flight_arrival is not None:
            earliest_ready = inbound_flight_arrival.astimezone(timezone.utc) + arrival_buffer
            if (
                inbound.ready_at < earliest_ready
                or not inbound.ready_at <= inbound.departure_at <= inbound.arrival_at
            ):
                _append_reason(reasons, "missed_transfer")
            if hotel is not None and inbound.arrival_at > hotel.latest_check_in_at:
                _append_reason(reasons, "late_check_in")
            result.extend(
                (
                    VerifiedTiming(label="flight_arrival", at=inbound_flight_arrival),
                    VerifiedTiming(label="transfer_ready", at=inbound.ready_at),
                    VerifiedTiming(label="inbound_transfer_departure", at=inbound.departure_at),
                    VerifiedTiming(label="hotel_arrival", at=inbound.arrival_at),
                )
            )
        if hotel is not None:
            result.append(VerifiedTiming(label="check_in_cutoff", at=hotel.latest_check_in_at))

    outbound = plan.outbound
    if outbound is None:
        _append_reason(reasons, "missing_source_data")
    else:
        if _airport_endpoint(outbound, "outbound") != request.destination_iata:
            _append_reason(reasons, "missing_source_data")
        if return_flight_departure is not None:
            latest_airport_arrival = return_flight_departure.astimezone(timezone.utc) - departure_buffer
            if (
                outbound.arrival_at > latest_airport_arrival
                or not outbound.ready_at <= outbound.departure_at <= outbound.arrival_at
            ):
                _append_reason(reasons, "missed_transfer")
            result.extend(
                (
                    VerifiedTiming(label="outbound_transfer_ready", at=outbound.ready_at),
                    VerifiedTiming(label="outbound_transfer_departure", at=outbound.departure_at),
                    VerifiedTiming(label="return_airport_arrival", at=outbound.arrival_at),
                    VerifiedTiming(label="return_flight_departure", at=return_flight_departure),
                )
            )
    if inbound is not None and outbound is not None and inbound.arrival_at >= outbound.ready_at:
        _append_reason(reasons, "no_stay_window")
    return tuple(result)


def _validate_candidate(
    request: TripRequest,
    search: SearchResult,
    plan: LocalPlan,
    now: datetime,
    arrival_buffer: timedelta,
    departure_buffer: timedelta,
) -> tuple[CandidateVerdict, tuple[int, int, float, str]]:
    reasons = list(plan.reason_codes)
    if "missed_check_in" in reasons:
        _append_reason(reasons, "late_check_in")
    flights = [offer for offer in search.flights if offer.flight_id == plan.flight_id]
    hotels = [offer for offer in search.hotels if offer.hotel_id == plan.hotel_id]
    flight = flights[0] if len(flights) == 1 else None
    hotel = hotels[0] if len(hotels) == 1 else None
    if flight is None or hotel is None or len(flights) > 1 or len(hotels) > 1:
        _append_reason(reasons, "id_mismatch")
        _append_reason(reasons, "missing_source_data")

    lines: list[PriceLine] = []
    evidence: list[SourceRef] = []
    if flight is not None:
        lines.extend(flight.price_lines)
        evidence.append(flight.source)
        if flight.currency != "EUR":
            _append_reason(reasons, "invalid_currency")
        required_categories = {"flight", "baggage"}
        present = {line.category for line in flight.price_lines}
        if not required_categories.issubset(present):
            _append_reason(reasons, "missing_source_data")
        if _expired(flight.source, now) or any(_expired(line.source, now) for line in flight.price_lines):
            _append_reason(reasons, "expired_offer")

        outbound_segments = flight.outbound
        inbound_segments = flight.inbound
        if (
            outbound_segments[0].origin_iata != request.origin_iata
            or outbound_segments[-1].destination_iata != request.destination_iata
            or inbound_segments[0].origin_iata != request.destination_iata
            or inbound_segments[-1].destination_iata != request.origin_iata
            or any(
                first.destination_iata != second.origin_iata
                or first.arrival_at > second.departure_at
                for first, second in zip(outbound_segments, outbound_segments[1:])
            )
            or any(
                first.destination_iata != second.origin_iata
                or first.arrival_at > second.departure_at
                for first, second in zip(inbound_segments, inbound_segments[1:])
            )
        ):
            _append_reason(reasons, "route_mismatch")
        if (
            outbound_segments[0].departure_at.date() != request.outbound_date
            or inbound_segments[0].departure_at.date() != request.return_date
        ):
            _append_reason(reasons, "date_mismatch")

    if hotel is not None:
        lines.extend(hotel.price_lines)
        evidence.append(hotel.source)
        if hotel.currency != "EUR":
            _append_reason(reasons, "invalid_currency")
        if not any(line.category == "hotel" for line in hotel.price_lines):
            _append_reason(reasons, "missing_source_data")
        if _expired(hotel.source, now) or any(_expired(line.source, now) for line in hotel.price_lines):
            _append_reason(reasons, "expired_offer")
        if (
            hotel.check_in_date != request.outbound_date
            or hotel.check_out_date != request.return_date
        ):
            _append_reason(reasons, "date_mismatch")
        if hotel.capacity < request.adults:
            _append_reason(reasons, "room_capacity")
        if not set(request.hotel_requirements).issubset(hotel.amenities):
            _append_reason(reasons, "unmet_hotel_requirement")

    if plan.inbound is not None:
        lines.extend(plan.inbound.price_lines)
    if plan.outbound is not None:
        lines.extend(plan.outbound.price_lines)
    if plan.inbound is None or not any(
        line.category == "inbound" for line in plan.inbound.price_lines
    ):
        _append_reason(reasons, "missing_source_data")
    if plan.outbound is None or not any(
        line.category == "outbound" for line in plan.outbound.price_lines
    ):
        _append_reason(reasons, "missing_source_data")

    transfers = tuple(transfer for transfer in (plan.inbound, plan.outbound) if transfer)
    for transfer in transfers:
        if request.transport_preference == "public_only" and transfer.mode.casefold() not in PUBLIC_MODES:
            _append_reason(reasons, "unsupported_transport")
        elif transfer.mode.casefold() not in APPROVED_MODES:
            _append_reason(reasons, "unsupported_transport")

    verified_times = _timings(request, flight, plan, hotel, reasons, arrival_buffer, departure_buffer)
    unique_lines = _deduplicate_lines(tuple(lines), reasons)
    for line in unique_lines:
        evidence.append(line.source)
        if line.amount_minor is None:
            _append_reason(reasons, "unknown_required_fee")

    if request.food_activity_allowance_minor is not None:
        allowance_source = SourceRef(
            kind="request",
            reference=f"{request.request_id}:food-activity-allowance",
            retrieved_at=now,
        )
        unique_lines = (
            *unique_lines,
            PriceLine(
                line_id=f"{request.request_id}:food-activity-allowance",
                category="allowance",
                amount_minor=request.food_activity_allowance_minor,
                source=allowance_source,
            ),
        )
        evidence.append(allowance_source)

    subtotal, total = summarize_party_total(
        [line.amount_minor for line in unique_lines]
    )
    if subtotal > request.max_total_minor:
        _append_reason(reasons, "over_budget")

    hard_failures = {
        "expired_offer", "invalid_currency", "route_mismatch", "date_mismatch",
        "missed_transfer", "late_check_in", "over_budget", "unsupported_transport",
        "room_capacity", "unmet_hotel_requirement", "id_mismatch", "duplicate_price_line",
        "no_stay_window",
    }
    incomplete = {"missing_source_data", "unknown_required_fee"}
    status = (
        "infeasible" if hard_failures.intersection(reasons)
        else "incomplete" if incomplete.intersection(reasons)
        else "verified"
    )
    repair_hint: Repair | None = None
    if status != "verified":
        if "late_check_in" in reasons:
            repair_hint = "late_check_in"
        elif "over_budget" in reasons or "missed_transfer" in reasons:
            repair_hint = "earlier_arrival"

    preference_rank = 0
    if request.transport_preference == "public_preferred" and any(
        transfer.mode.casefold() not in PUBLIC_MODES for transfer in transfers
    ):
        preference_rank = 1
    arrival_timestamp = (
        flight.outbound[-1].arrival_at.timestamp()
        if flight is not None else float("inf")
    )
    verdict = CandidateVerdict(
        flight_id=plan.flight_id,
        hotel_id=plan.hotel_id,
        status=status,
        known_subtotal_minor=subtotal,
        total_minor=total,
        reason_codes=tuple(reasons),
        price_lines=unique_lines,
        evidence=tuple(dict.fromkeys(evidence)),
        verified_times=verified_times,
        repair_hint=repair_hint,
    )
    return verdict, (
        subtotal, preference_rank, arrival_timestamp, plan.flight_id + "\0" + plan.hotel_id
    )


def validate_itinerary(
    request: TripRequest,
    search: SearchResult,
    local_plans: tuple[LocalPlan, ...],
    *,
    now: datetime | None = None,
) -> ValidationResult:
    """Validate all candidate plans, rank only fully passing itineraries, and retain evidence."""
    reference_time = now if now is not None else datetime.now(timezone.utc)
    if reference_time.utcoffset() is None:
        raise ValueError("Validation clock must be timezone-aware.")
    if (search.request_id, search.revision) != (request.request_id, request.revision):
        raise ValueError("Search result belongs to a stale or different trip revision.")
    if any(
        (plan.request_id, plan.revision) != (request.request_id, request.revision)
        for plan in local_plans
    ):
        raise ValueError("Local plan belongs to a stale or different trip revision.")

    destination = load_catalog(request.destination_city_id, "destinations")
    arrival_buffer = timedelta(minutes=destination["arrival_buffer_minutes"])
    departure_buffer = timedelta(minutes=destination["departure_buffer_minutes"])
    with observe("tool.validate_itinerary") as span:
        candidates = [
            _validate_candidate(request, search, plan, reference_time, arrival_buffer, departure_buffer)
            for plan in local_plans
        ]
        verdicts = tuple(verdict for verdict, _ in candidates)
        passing = [
            (verdict, rank)
            for verdict, rank in candidates
            if verdict.status == "verified" and verdict.total_minor is not None
        ]
        passing.sort(key=lambda item: item[1])
        recommended = (
            (passing[0][0].flight_id, passing[0][0].hotel_id) if passing else None
        )
        backup = (
            (passing[1][0].flight_id, passing[1][0].hotel_id)
            if len(passing) > 1 else None
        )
        repair_hint = None
        if recommended is None:
            hints = [verdict.repair_hint for verdict in verdicts if verdict.repair_hint]
            if "late_check_in" in hints:
                repair_hint = "late_check_in"
            elif hints:
                repair_hint = "earlier_arrival"
        span.set_attribute("travel.tool.outcome", "verified" if recommended else "no_valid_candidate")
        span.set_attribute("travel.tool.candidate_count", len(verdicts))
        span.set_attribute(
            "travel.reason_codes",
            sorted({code for verdict in verdicts for code in verdict.reason_codes}),
        )
        return ValidationResult(
            request_id=request.request_id,
            revision=request.revision,
            verdicts=verdicts,
            recommended=recommended,
            backup=backup,
            repair_hint=repair_hint,
        )
