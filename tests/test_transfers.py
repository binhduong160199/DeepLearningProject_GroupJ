"""Unit tests for the Local Logistics Transfer Tool."""

from datetime import datetime

import pytest

from app.tools.transfers import find_airport_transfer


def test_late_flight_taxi_fallback():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-10T21:40:00+00:00"
        ),
        adults=2,
        direction="inbound",
        latest_check_in_at=datetime.fromisoformat(
            "2027-03-10T23:30:00+00:00"
        ),
    )

    assert error is None
    assert plan is not None
    assert plan.mode == "taxi"
    assert plan.ready_at.strftime("%H:%M") == "22:25"
    assert plan.arrival_at.strftime("%H:%M") == "23:05"
    assert plan.price_lines[0].amount_minor == 7000


def test_early_flight_public_transport():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-10T20:40:00+00:00"
        ),
        adults=2,
        direction="inbound",
    )

    assert error is None
    assert plan is not None
    assert plan.mode == "metro"
    assert plan.ready_at.strftime("%H:%M") == "21:25"
    assert plan.departure_at.strftime("%H:%M") == "21:35"
    assert plan.arrival_at.strftime("%H:%M") == "22:15"
    assert plan.price_lines[0].amount_minor == 2000


def test_public_transport_only():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-10T21:40:00+00:00"
        ),
        adults=2,
        direction="inbound",
        transport_preference="public_only",
    )

    assert plan is None
    assert error == "missed_transfer"


def test_missed_hotel_check_in():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="baixa",
        flight_time=datetime.fromisoformat(
            "2027-03-10T21:40:00+00:00"
        ),
        adults=2,
        direction="inbound",
        latest_check_in_at=datetime.fromisoformat(
            "2027-03-10T22:30:00+00:00"
        ),
    )

    assert plan is None
    assert error == "missed_check_in"


def test_return_airport_transfer():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-13T16:00:00+00:00"
        ),
        adults=2,
        direction="outbound",
    )

    assert error is None
    assert plan is not None
    assert plan.mode == "metro"
    assert plan.departure_at.strftime("%H:%M") == "13:00"
    assert plan.arrival_at.strftime("%H:%M") == "13:40"
    assert plan.price_lines[0].amount_minor == 2000


def test_madrid_airport_bus():
    plan, error = find_airport_transfer(
        city_id="madrid",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-04-14T19:45:00+02:00"
        ),
        adults=2,
        direction="inbound",
    )

    assert error is None
    assert plan is not None
    assert plan.mode == "airport_bus"
    assert plan.departure_at.strftime("%H:%M") == "20:45"
    assert plan.price_lines[0].amount_minor == 1600


def test_missing_schedule():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-05-01T10:00:00+01:00"
        ),
        adults=2,
        direction="inbound",
    )

    assert plan is None
    assert error == "missing_schedule"


def test_unknown_hotel_area():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="unknown_area",
        flight_time=datetime.fromisoformat(
            "2027-03-10T20:40:00+00:00"
        ),
        adults=2,
        direction="inbound",
    )

    assert plan is None
    assert error == "unknown_hotel_area"


def test_invalid_passenger_count():
    with pytest.raises(ValueError):
        find_airport_transfer(
            city_id="lisbon",
            hotel_area="center",
            flight_time=datetime.fromisoformat(
                "2027-03-10T20:40:00+00:00"
            ),
            adults=0,
            direction="inbound",
        )


def test_missing_timezone():
    with pytest.raises(ValueError):
        find_airport_transfer(
            city_id="lisbon",
            hotel_area="center",
            flight_time=datetime(2027, 3, 10, 20, 40),
            adults=2,
            direction="inbound",
        )


def test_overnight_transfer():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-10T22:50:00+00:00"
        ),
        adults=2,
        direction="inbound",
        latest_check_in_at=datetime.fromisoformat(
            "2027-03-11T01:30:00+00:00"
        ),
    )

    assert error is None
    assert plan is not None
    assert plan.mode == "taxi"
    assert plan.arrival_at.isoformat() == (
        "2027-03-11T00:15:00+00:00"
    )


def test_return_public_transport_too_late():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-13T09:00:00+00:00"
        ),
        adults=2,
        direction="outbound",
        transport_preference="public_only",
    )

    assert plan is None
    assert error == "missed_transfer"


def test_taxi_capacity_exceeded():
    plan, error = find_airport_transfer(
        city_id="lisbon",
        hotel_area="center",
        flight_time=datetime.fromisoformat(
            "2027-03-10T21:40:00+00:00"
        ),
        adults=5,
        direction="inbound",
    )

    assert plan is None
    assert error == "taxi_capacity_exceeded"
