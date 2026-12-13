"""Component tests for Member 2 flight normalization, pricing, Duffel adapter, and shortlisting."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app import fixtures
from app.agents.search import run_search
from app.contracts import FlightOffer, FlightSegment, PriceLine, SourceRef, TripRequest
from app.providers.duffel import (
    DuffelFlightProvider,
    build_duffel_offer_request_payload,
    normalize_duffel_response,
    refresh_if_expired,
)
from app.providers.fixture_flights import (
    DEFAULT_FIXTURE_CLOCK,
    DEFAULT_FIXTURES_DIR,
    FixtureFlightProvider,
    normalize_fixture_payload,
)
from app.tools.flights import (
    FlightSearchArgs,
    offer_cost_summary,
    search_flights,
    shortlist_flights,
)
from app.workflow import build_workflow


def _lisbon_args(**overrides) -> FlightSearchArgs:
    base = {
        "origin_iata": "LHR",
        "destination_iata": "LIS",
        "outbound_date": date(2027, 3, 10),
        "return_date": date(2027, 3, 13),
        "adults": 2,
        "carry_on_per_person": 1,
        "cabin": "economy",
    }
    base.update(overrides)
    return FlightSearchArgs(**base)


def test_fixture_carry_on_pricing_compares_300_plus_80_against_340_included():
    result = search_flights(_lisbon_args(), now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "ok"
    assert result.provider_mode == "fixture"
    assert len(result.offers) == 3

    by_id = {offer.flight_id: offer for offer in result.offers}

    # Offer A: EUR 300 fare + two EUR 40 carry-on charges = EUR 80 party add-on -> EUR 380 total
    offer_a = by_id["A"]
    assert offer_a.provider_offer_id == "off_fixture_lhr_lis_a"
    a_lines = {line.category: line for line in offer_a.price_lines}
    assert a_lines["flight"].amount_minor == 30000
    assert a_lines["baggage"].amount_minor == 8000
    assert offer_cost_summary(offer_a.price_lines) == (True, 38000)

    # Offer B: EUR 340 fare + confirmed included carry-on (0) -> EUR 340 total, ranked first
    offer_b = by_id["B"]
    b_lines = {line.category: line for line in offer_b.price_lines}
    assert b_lines["flight"].amount_minor == 34000
    assert b_lines["baggage"].amount_minor == 0
    assert offer_b.included_carry_on_per_person == 1
    assert offer_cost_summary(offer_b.price_lines) == (True, 34000)
    assert result.offers[0].flight_id == "B"
    assert result.offers[1].flight_id == "A"

    # Offer C: unknown mandatory baggage fee remains visibly incomplete with reason
    offer_c = by_id["C"]
    c_lines = {line.category: line for line in offer_c.price_lines}
    assert c_lines["flight"].amount_minor == 28000
    assert c_lines["baggage"].amount_minor is None
    assert c_lines["baggage"].unknown_reason == "carrier_carry_on_fee_unknown"
    assert offer_cost_summary(offer_c.price_lines) == (False, 28000)
    assert result.offers[2].flight_id == "C"


def test_zero_carry_on_request_sets_zero_baggage_line_even_when_fee_unknown():
    result = search_flights(_lisbon_args(carry_on_per_person=0), now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "ok"
    by_id = {offer.flight_id: offer for offer in result.offers}
    for flight_id in ("A", "B", "C"):
        bag_line = next(line for line in by_id[flight_id].price_lines if line.category == "baggage")
        assert bag_line.amount_minor == 0
        assert bag_line.unknown_reason is None


def test_fixture_no_offers_is_distinct_from_timeout():
    args = _lisbon_args(outbound_date=date(2027, 3, 20), return_date=date(2027, 3, 23))
    result = search_flights(args, now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "no_offers"
    assert result.offers == ()


def test_expired_and_unsupported_currency_fixture_offers_are_excluded():
    args = _lisbon_args(outbound_date=date(2027, 3, 25), return_date=date(2027, 3, 28))
    result = search_flights(args, now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "expired_offers"
    assert result.offers == ()

    # When evaluated before EXP1's expiry, only the EUR offer survives while GBP is rejected.
    early_clock = datetime(2027, 2, 27, 12, 0, tzinfo=timezone.utc)
    before_expiry = search_flights(args, now=early_clock)
    assert before_expiry.status == "ok"
    assert [offer.flight_id for offer in before_expiry.offers] == ["EXP1"]


def test_missing_timezone_offset_resolves_from_airport_and_unknown_airport_is_unavailable():
    # Madrid fixture MA omits timezone offsets on outbound segments (LHR BST +01:00 -> MAD CEST +02:00)
    mad_args = _lisbon_args(
        destination_iata="MAD",
        outbound_date=date(2027, 4, 14),
        return_date=date(2027, 4, 17),
    )
    result = search_flights(mad_args, now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "ok"
    ma = next(offer for offer in result.offers if offer.flight_id == "MA")
    assert ma.outbound[0].departure_at.utcoffset().total_seconds() == 3600
    assert ma.outbound[0].arrival_at.utcoffset().total_seconds() == 7200

    # Unresolved naive timestamp for an airport without configured timezone -> unavailable
    payload = {
        "fixture_id": "unresolved-tz",
        "offers": [
            {
                "flight_id": "U1",
                "currency": "EUR",
                "party_fare_minor": 25000,
                "included_carry_on_per_person": 1,
                "outbound": [
                    {
                        "origin_iata": "LHR",
                        "destination_iata": "LIS",
                        "departure_at": "2027-03-10T10:00:00",
                        "arrival_at": "2027-03-10T13:00:00",
                    }
                ],
                "inbound": [
                    {
                        "origin_iata": "LIS",
                        "destination_iata": "LHR",
                        "departure_at": "2027-03-13T10:00:00",
                        "arrival_at": "2027-03-13T13:00:00",
                    }
                ],
            }
        ],
    }
    unresolved = normalize_fixture_payload(
        payload, _lisbon_args(), now=DEFAULT_FIXTURE_CLOCK, airport_timezones={}
    )
    assert unresolved.status == "unavailable"
    assert unresolved.offers == ()


def test_shortlist_caps_at_three_preserves_earlier_arrival_and_applies_repair_hint():
    src = SourceRef(kind="fixture", reference="unit", retrieved_at=DEFAULT_FIXTURE_CLOCK)

    def make_offer(fid: str, fare: int, arrive_hour: int) -> FlightOffer:
        return FlightOffer(
            flight_id=fid,
            outbound=(
                FlightSegment(
                    origin_iata="LHR",
                    destination_iata="LIS",
                    departure_at=datetime(2027, 3, 10, arrive_hour - 3, 0, tzinfo=timezone.utc),
                    arrival_at=datetime(2027, 3, 10, arrive_hour, 0, tzinfo=timezone.utc),
                ),
            ),
            inbound=(
                FlightSegment(
                    origin_iata="LIS",
                    destination_iata="LHR",
                    departure_at=datetime(2027, 3, 13, 15, 0, tzinfo=timezone.utc),
                    arrival_at=datetime(2027, 3, 13, 18, 0, tzinfo=timezone.utc),
                ),
            ),
            price_lines=(
                PriceLine(line_id=f"{fid}:flight", category="flight", amount_minor=fare, source=src),
                PriceLine(line_id=f"{fid}:baggage", category="baggage", amount_minor=0, source=src),
            ),
            source=src,
        )

    offers = [
        make_offer("L1", 25000, 22),
        make_offer("L2", 26000, 22),
        make_offer("L3", 27000, 21),
        make_offer("E1", 32000, 19),
    ]
    shortlisted = shortlist_flights(offers)
    assert len(shortlisted) == 3
    assert "E1" in {offer.flight_id for offer in shortlisted}

    repaired = shortlist_flights(offers, repair_hint="earlier_arrival")
    assert [offer.flight_id for offer in repaired] == ["E1"]


def test_duffel_payload_and_response_normalization():
    args = _lisbon_args()
    payload = build_duffel_offer_request_payload(args)
    assert payload["data"]["slices"] == [
        {"origin": "LHR", "destination": "LIS", "departure_date": "2027-03-10"},
        {"origin": "LIS", "destination": "LHR", "departure_date": "2027-03-13"},
    ]
    assert payload["data"]["passengers"] == [{"type": "adult"}, {"type": "adult"}]
    assert payload["data"]["cabin_class"] == "economy"

    raw = json.loads((DEFAULT_FIXTURES_DIR / "duffel_sample_response.json").read_text(encoding="utf-8"))
    result = normalize_duffel_response(raw, args, now=DEFAULT_FIXTURE_CLOCK)
    assert result.status == "ok"
    assert result.provider_mode == "sandbox"
    assert len(result.offers) == 3

    by_id = {offer.provider_offer_id: offer for offer in result.offers}
    late = by_id["off_duffel_late_bag_fee"]
    assert late.source.kind == "sandbox"
    assert late.source.expires_at == datetime(2027, 3, 1, 12, 30, tzinfo=timezone.utc)
    # Naive Duffel timestamps resolved via LHR/LIS timezones
    assert late.outbound[0].departure_at.tzinfo is not None
    assert late.outbound[0].arrival_at.tzinfo is not None
    late_lines = {line.category: line for line in late.price_lines}
    assert late_lines["flight"].amount_minor == 30000
    assert late_lines["baggage"].amount_minor == 8000

    early = by_id["off_duffel_earlier_included"]
    early_lines = {line.category: line for line in early.price_lines}
    assert early_lines["flight"].amount_minor == 34000
    assert early_lines["baggage"].amount_minor == 0
    assert early.included_carry_on_per_person == 1

    unknown = by_id["off_duffel_unknown_bag"]
    unknown_lines = {line.category: line for line in unknown.price_lines}
    assert unknown_lines["baggage"].amount_minor is None
    assert unknown_lines["baggage"].unknown_reason == "duffel_carry_on_fee_unknown"


def test_duffel_timeout_bounded_retry_and_transient_recovery():
    timeout_calls = 0

    def always_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal timeout_calls
        timeout_calls += 1
        assert request.headers["Authorization"] == "Bearer duffel_test_token"
        assert request.headers["Duffel-Version"] == "v2"
        raise httpx.ReadTimeout("provider timeout")

    with httpx.Client(transport=httpx.MockTransport(always_timeout)) as http:
        provider = DuffelFlightProvider(
            access_token="duffel_test_token", http=http, max_retries=2, retry_delay=0.0
        )
        result = search_flights(_lisbon_args(), provider=provider, now=DEFAULT_FIXTURE_CLOCK)

    assert timeout_calls == 3  # 1 initial + 2 retries
    assert result.status == "timeout"
    assert result.offers == ()

    # Transient 503 followed by 200 succeeds on retry
    raw = json.loads((DEFAULT_FIXTURES_DIR / "duffel_sample_response.json").read_text(encoding="utf-8"))
    attempts = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="temporarily unavailable")
        return httpx.Response(200, json=raw)

    with httpx.Client(transport=httpx.MockTransport(flaky)) as http:
        provider = DuffelFlightProvider(
            access_token="duffel_test_token", http=http, max_retries=2, retry_delay=0.0
        )
        recovered = search_flights(_lisbon_args(), provider=provider, now=DEFAULT_FIXTURE_CLOCK)

    assert attempts == 2
    assert recovered.status == "ok"
    assert len(recovered.offers) == 3


def test_duffel_expired_offer_triggers_refresh_with_new_offer_id():
    raw = json.loads((DEFAULT_FIXTURES_DIR / "duffel_sample_response.json").read_text(encoding="utf-8"))
    args = _lisbon_args()
    initial = normalize_duffel_response(raw, args, now=DEFAULT_FIXTURE_CLOCK)
    original_offer = initial.offers[0]

    refreshed_payload = json.loads(json.dumps(raw))
    refreshed_payload["data"]["offers"] = [refreshed_payload["data"]["offers"][1]]
    refreshed_payload["data"]["offers"][0]["id"] = "off_duffel_refreshed_999"
    refreshed_payload["data"]["offers"][0]["total_amount"] = "355.00"
    refreshed_payload["data"]["offers"][0]["expires_at"] = "2027-03-01T14:00:00Z"

    def refresh_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=refreshed_payload)

    after_expiry = datetime(2027, 3, 1, 13, 0, tzinfo=timezone.utc)
    with httpx.Client(transport=httpx.MockTransport(refresh_transport)) as http:
        provider = DuffelFlightProvider(
            access_token="duffel_test_token", http=http, max_retries=0, retry_delay=0.0
        )
        was_refreshed, fresh_result = refresh_if_expired(
            original_offer, args, provider, now=after_expiry
        )

    assert was_refreshed is True
    assert fresh_result.status == "ok"
    assert fresh_result.offers[0].provider_offer_id == "off_duffel_refreshed_999"
    assert fresh_result.offers[0].price_lines[0].amount_minor == 35500


def test_run_search_integrates_with_member1_workflow():
    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 2}
    )
    flow = build_workflow(run_search, fixtures.local, fixtures.validate)
    state = flow.invoke({"request": request})
    search_result = state["search"]
    assert search_result.request_id == request.request_id
    assert search_result.revision == request.revision
    assert search_result.statuses == {"flights": "ok", "hotels": "ok"}
    assert len(search_result.flights) == 3
    assert len(search_result.hotels) == 3
    assert state["result"].recommended == ("B", "H1")
    assert state["result"].verdicts[0].total_minor == 68000
