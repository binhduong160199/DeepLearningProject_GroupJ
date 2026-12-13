"""Component tests for Member 2 hotel catalog filtering, fee calculation, and check-in cutoffs."""

from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import uuid4

from app.contracts import TripRequest
from app.tools.hotels import DEFAULT_FIXTURE_CLOCK, search_hotels


def _trip_request(**overrides) -> TripRequest:
    base = {
        "request_id": uuid4(),
        "revision": 1,
        "origin_iata": "LHR",
        "destination_iata": "LIS",
        "destination_city_id": "lisbon",
        "outbound_date": date(2027, 3, 10),
        "return_date": date(2027, 3, 13),
        "adults": 2,
        "max_total_minor": 75000,
        "carry_on_per_person": 1,
    }
    base.update(overrides)
    return TripRequest.model_validate(base)


def test_three_90_euro_nights_plus_30_euro_one_time_fee_equals_300_euro_stay():
    result = search_hotels(_trip_request(), now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "ok"
    assert len(result.offers) == 3

    # H1 is cheapest complete option: 3 * EUR 90 + EUR 30 per_stay = EUR 300
    h1 = result.offers[0]
    assert h1.hotel_id == "H1"
    assert h1.hotel_area == "center"
    assert h1.check_in_date == date(2027, 3, 10)
    assert h1.check_out_date == date(2027, 3, 13)
    assert h1.check_in_policy == "Standard check-in until 23:30 local time"
    assert h1.latest_check_in_at == datetime(2027, 3, 10, 23, 30, tzinfo=timezone.utc)
    lines = {line.line_id: line for line in h1.price_lines}
    assert lines["H1:room"].amount_minor == 27000
    assert lines["H1:fee:cleaning"].amount_minor == 3000
    assert sum(line.amount_minor for line in h1.price_lines) == 30000


def test_per_traveler_and_per_night_fees_and_capacity_exclusion():
    result = search_hotels(_trip_request(adults=2), now=DEFAULT_FIXTURE_CLOCK, limit=10)
    assert result.status == "ok"
    by_id = {offer.hotel_id: offer for offer in result.offers}

    # H3 has capacity 1 and must be excluded for 2 adults
    assert "H3" not in by_id

    # H2: 3 * 10000 + 2 adults * 1000 per_traveler = 32000
    h2 = by_id["H2"]
    h2_lines = {line.line_id: line for line in h2.price_lines}
    assert h2_lines["H2:room"].amount_minor == 30000
    assert h2_lines["H2:fee:city_tax"].amount_minor == 2000

    # H4: 3 * 11500 + 3 nights * 1500 per_night = 39000
    h4 = by_id["H4"]
    h4_lines = {line.line_id: line for line in h4.price_lines}
    assert h4_lines["H4:room"].amount_minor == 34500
    assert h4_lines["H4:fee:resort_fee"].amount_minor == 4500

    # H5: unknown mandatory fee stays visibly incomplete and sorted after complete options
    h5 = by_id["H5"]
    h5_lines = {line.line_id: line for line in h5.price_lines}
    assert h5_lines["H5:room"].amount_minor == 24000
    assert h5_lines["H5:fee:municipal_levy"].amount_minor is None
    assert h5_lines["H5:fee:municipal_levy"].unknown_reason == "local_city_tax_unconfirmed"
    assert result.offers[-1].hotel_id == "H5"


def test_after_midnight_cutoff_resolves_explicit_next_calendar_date_and_timezone():
    lisbon = search_hotels(_trip_request(), now=DEFAULT_FIXTURE_CLOCK, limit=10)
    h2 = next(offer for offer in lisbon.offers if offer.hotel_id == "H2")
    assert h2.latest_check_in_at.date() == date(2027, 3, 11)
    assert h2.latest_check_in_at.hour == 1
    assert h2.latest_check_in_at.minute == 30
    assert h2.latest_check_in_at.utcoffset().total_seconds() == 0

    # Madrid during CEST (+02:00)
    madrid_req = _trip_request(
        destination_iata="MAD",
        destination_city_id="madrid",
        outbound_date=date(2027, 4, 14),
        return_date=date(2027, 4, 17),
    )
    madrid = search_hotels(madrid_req, now=DEFAULT_FIXTURE_CLOCK, limit=10)
    assert madrid.status == "ok"
    m2 = next(offer for offer in madrid.offers if offer.hotel_id == "M2")
    assert m2.latest_check_in_at.date() == date(2027, 4, 15)
    assert m2.latest_check_in_at.hour == 2
    assert m2.latest_check_in_at.minute == 0
    assert m2.latest_check_in_at.utcoffset().total_seconds() == 7200


def test_stay_outside_catalog_coverage_and_unsupported_destination_are_rejected():
    outside = search_hotels(
        _trip_request(outbound_date=date(2027, 8, 1), return_date=date(2027, 8, 4)),
        now=DEFAULT_FIXTURE_CLOCK,
    )
    assert outside.status == "outside_catalog_coverage"
    assert outside.offers == ()

    # Partial overlap (check-in inside, last night outside 2027-06-30) must also reject
    partial = search_hotels(
        _trip_request(outbound_date=date(2027, 6, 29), return_date=date(2027, 7, 2)),
        now=DEFAULT_FIXTURE_CLOCK,
    )
    assert partial.status == "outside_catalog_coverage"

    unsupported = search_hotels(
        _trip_request(destination_city_id="unknown_city"),
        now=DEFAULT_FIXTURE_CLOCK,
    )
    assert unsupported.status == "unsupported_destination"


def test_hard_amenity_requirements_and_late_check_in_repair_filter():
    req = _trip_request(hotel_requirements=("elevator",))
    filtered = search_hotels(req, now=DEFAULT_FIXTURE_CLOCK)
    assert filtered.status == "ok"
    assert [offer.hotel_id for offer in filtered.offers] == ["H1", "H4"]

    repaired = search_hotels(_trip_request(), repair_hint="late_check_in", now=DEFAULT_FIXTURE_CLOCK)
    assert repaired.status == "ok"
    assert {offer.hotel_id for offer in repaired.offers} == {"H2", "H4"}
    assert "H1" not in {offer.hotel_id for offer in repaired.offers}
