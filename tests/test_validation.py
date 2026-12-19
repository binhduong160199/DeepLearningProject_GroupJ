from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app import fixtures
from app.contracts import PriceLine, TripRequest
from app.tools.validate_itinerary import summarize_party_total, validate_itinerary

FIXED_NOW = datetime(2027, 3, 1, 12, tzinfo=timezone.utc)


def _request(**overrides) -> TripRequest:
    return TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 3} | overrides
    )


def _candidate(request: TripRequest, repair: str | None = None):
    search = fixtures.search(request, repair)
    plans = fixtures.local(request, search)
    return search, plans


def test_party_total_sums_integer_cents_and_preserves_unknown_amounts():
    assert summarize_party_total([30000, 8000, 30000, 7000, 2000]) == (77000, 77000)
    assert summarize_party_total([34000, 0, 30000, 2000, 2000]) == (68000, 68000)
    assert summarize_party_total([34000, None, 30000]) == (64000, None)


def test_demo_costs_are_whole_party_totals_and_only_feasible_option_is_recommended():
    request = _request()
    search, plans = _candidate(request)
    first = validate_itinerary(request, search, plans, now=FIXED_NOW)
    assert first.recommended is None
    assert first.verdicts[0].known_subtotal_minor == 77000
    assert first.verdicts[0].reason_codes == ("over_budget",)
    assert first.repair_hint == "earlier_arrival"

    replacement_search, replacement_plans = _candidate(request, "earlier_arrival")
    replacement = validate_itinerary(
        request, replacement_search, replacement_plans, now=FIXED_NOW
    )
    assert replacement.recommended == ("B", "H1")
    assert replacement.verdicts[0].total_minor == 68000
    assert replacement.verdicts[0].status == "verified"
    assert replacement.backup is None
    assert replacement.verdicts[0].price_lines
    assert replacement.verdicts[0].evidence
    assert {timing.label for timing in replacement.verdicts[0].verified_times} >= {
        "flight_arrival", "hotel_arrival", "check_in_cutoff", "return_airport_arrival"
    }


def test_unknown_required_fee_reports_partial_subtotal_without_recommending():
    request = _request()
    search, plans = _candidate(request)
    flight = search.flights[0]
    baggage = next(line for line in flight.price_lines if line.category == "baggage")
    unknown_baggage = baggage.model_copy(
        update={"amount_minor": None, "unknown_reason": "carrier_fee_unconfirmed"}
    )
    changed_flight = flight.model_copy(
        update={
            "price_lines": tuple(
                unknown_baggage if line.line_id == baggage.line_id else line
                for line in flight.price_lines
            )
        }
    )
    changed_search = search.model_copy(update={"flights": (changed_flight,)})

    result = validate_itinerary(request, changed_search, plans, now=FIXED_NOW)
    verdict = result.verdicts[0]
    assert verdict.status == "incomplete"
    assert verdict.known_subtotal_minor == 69000
    assert verdict.total_minor is None
    assert "unknown_required_fee" in verdict.reason_codes
    assert result.recommended is None


def test_expired_quote_and_conflicting_duplicate_line_are_rejected():
    request = _request()
    search, plans = _candidate(request)
    flight = search.flights[0]
    expired_source = flight.source.model_copy(
        update={"expires_at": datetime(2027, 3, 1, 11, 59, tzinfo=timezone.utc)}
    )
    expired_flight = flight.model_copy(update={"source": expired_source})
    expired = validate_itinerary(
        request, search.model_copy(update={"flights": (expired_flight,)}), plans,
        now=FIXED_NOW,
    )
    assert "expired_offer" in expired.verdicts[0].reason_codes
    assert expired.verdicts[0].status == "infeasible"

    source = flight.price_lines[0].source
    conflict = PriceLine(
        line_id=flight.price_lines[0].line_id,
        category="flight",
        amount_minor=flight.price_lines[0].amount_minor + 1,
        source=source,
    )
    duplicate_flight = flight.model_copy(
        update={"price_lines": (*flight.price_lines, conflict)}
    )
    duplicate = validate_itinerary(
        request, search.model_copy(update={"flights": (duplicate_flight,)}), plans,
        now=FIXED_NOW,
    )
    assert "duplicate_price_line" in duplicate.verdicts[0].reason_codes
    assert duplicate.verdicts[0].status == "infeasible"


def test_cutoff_crossing_midnight_uses_offset_aware_calendar_timestamps():
    request = _request()
    search, plans = _candidate(request)
    hotel = search.hotels[0].model_copy(
        update={"latest_check_in_at": datetime(2027, 3, 11, 1, 30, tzinfo=timezone.utc)}
    )
    inbound = plans[0].inbound.model_copy(
        update={"arrival_at": datetime(2027, 3, 11, 1, 40, tzinfo=timezone.utc)}
    )
    result = validate_itinerary(
        request,
        search.model_copy(update={"hotels": (hotel,)}),
        (plans[0].model_copy(update={"inbound": inbound}),),
        now=FIXED_NOW,
    )
    assert "late_check_in" in result.verdicts[0].reason_codes
    assert result.verdicts[0].repair_hint == "late_check_in"


def test_missed_transfer_and_public_only_fallback_are_rejected():
    request = _request(transport_preference="public_only")
    search = fixtures.search(request, None)
    plans = fixtures.local(
        request.model_copy(update={"transport_preference": "any"}), search
    )
    plan = plans[0]
    inbound = plan.inbound.model_copy(
        update={"departure_at": datetime(2027, 3, 10, 22, 0, tzinfo=timezone.utc)}
    )
    result = validate_itinerary(
        request, search, (plan.model_copy(update={"inbound": inbound}),), now=FIXED_NOW
    )
    assert result.verdicts[0].status == "infeasible"
    assert "unsupported_transport" in result.verdicts[0].reason_codes
    assert "missed_transfer" in result.verdicts[0].reason_codes


@pytest.mark.parametrize("direction", ["inbound", "outbound"])
def test_airport_transfer_must_respect_configured_buffer(direction):
    request = _request()
    search, plans = _candidate(request, "earlier_arrival")
    plan = plans[0]
    flight = search.flights[0]
    if direction == "inbound":
        early = flight.outbound[-1].arrival_at + timedelta(minutes=44)
        transfer = plan.inbound.model_copy(update={"ready_at": early})
    else:
        late = flight.inbound[0].departure_at - timedelta(minutes=1)
        transfer = plan.outbound.model_copy(update={"arrival_at": late})

    verdict = validate_itinerary(
        request, search, (plan.model_copy(update={direction: transfer}),), now=FIXED_NOW,
    )

    assert verdict.recommended is None
    assert verdict.verdicts[0].status == "infeasible"
    assert "missed_transfer" in verdict.verdicts[0].reason_codes


def test_stale_handoffs_and_wrong_return_airport_target_are_rejected():
    request = _request(max_total_minor=80000)
    search, plans = _candidate(request)
    with pytest.raises(ValueError, match="stale or different"):
        validate_itinerary(
            request, search.model_copy(update={"revision": request.revision - 1}),
            plans, now=FIXED_NOW,
        )

    wrong_target = plans[0].outbound.model_copy(update={"destination_iata": request.origin_iata})
    result = validate_itinerary(
        request, search,
        (plans[0].model_copy(update={"outbound": wrong_target}),),
        now=FIXED_NOW,
    )
    assert result.verdicts[0].status == "incomplete"
    assert "missing_source_data" in result.verdicts[0].reason_codes


@pytest.mark.parametrize(
    ("airport", "city"),
    [("LIS", "lisbon"), ("MAD", "madrid")],
)
def test_airport_bus_transfer_uses_destination_airport_for_both_directions(airport, city):
    request = _request(
        destination_iata=airport,
        destination_city_id=city,
        transport_preference="public_only",
    )
    fixture_request = request.model_copy(
        update={"destination_iata": "LIS", "destination_city_id": "lisbon"}
    )
    search = fixtures.search(fixture_request, "earlier_arrival")
    flight = search.flights[0].model_copy(
        update={
            "outbound": tuple(
                segment.model_copy(update={"destination_iata": airport})
                for segment in search.flights[0].outbound
            ),
            "inbound": tuple(
                segment.model_copy(update={"origin_iata": airport})
                for segment in search.flights[0].inbound
            ),
        }
    )
    search = search.model_copy(update={"flights": (flight,)})
    plans = fixtures.local(
        request.model_copy(update={"transport_preference": "any"}), search
    )
    plan = plans[0].model_copy(
        update={
            "inbound": plans[0].inbound.model_copy(
                update={
                    "direction": "inbound",
                    "from_area": airport,
                    "to_area": "center",
                    "origin_iata": None,
                    "mode": "airport_bus",
                }
            ),
            "outbound": plans[0].outbound.model_copy(
                update={
                    "direction": "outbound",
                    "from_area": "center",
                    "to_area": airport,
                    "destination_iata": None,
                    "mode": "airport_bus",
                }
            ),
        }
    )

    result = validate_itinerary(request, search, (plan,), now=FIXED_NOW)
    assert result.recommended == ("B", "H1")
    assert result.verdicts[0].total_minor == 68000

    wrong_target = plan.model_copy(
        update={
            "outbound": plan.outbound.model_copy(update={"to_area": request.origin_iata})
        }
    )
    rejected = validate_itinerary(request, search, (wrong_target,), now=FIXED_NOW)
    assert rejected.recommended is None
    assert "missing_source_data" in rejected.verdicts[0].reason_codes
