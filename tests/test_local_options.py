"""Unit tests for local activities and dining recommendations."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.tools.local_options import (
    search_local_options,
    check_dietary_match,
    is_open,
    normalize_tag,
)

from app.tools.weather import get_fixture_forecast


TZ = ZoneInfo("Europe/Lisbon")


@pytest.fixture
def forecast():
    return get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 14),
    )


def get_options(forecast, day=10, **kwargs):

    parameters = {
        "city_id": "lisbon",
        "hotel_area": "center",
        "adults": 2,
        "activity_start": datetime(
            2027, 3, day, 10, tzinfo=TZ
        ),
        "dining_start": datetime(
            2027, 3, day, 19, tzinfo=TZ
        ),
        "forecast": forecast,
        "dietary_preferences": ("vegetarian",),
    }

    parameters.update(kwargs)

    return search_local_options(**parameters)


def test_outdoor_activity_priority(forecast):
    result = get_options(forecast, day=10)

    assert result["activities"]
    assert result["activities"][0]["type"] == "outdoor"


def test_indoor_only_on_rainy_day(forecast):
    result = get_options(forecast, day=11)

    assert result["activities"]
    assert all(
        item["type"] == "indoor"
        for item in result["activities"]
    )


def test_conditional_weather(forecast):
    result = get_options(forecast, day=14)

    assert result["activities"]

    assert all(
        item["conditional"]
        for item in result["activities"]
    )

    assert {
        item["type"] for item in result["activities"]
    } == {"indoor", "outdoor"}


def test_vegetarian_restaurants(forecast):
    result = get_options(forecast)

    assert result["restaurants"]

    assert all(
        "vegetarian" in item["dietary_tags"]
        for item in result["restaurants"]
    )


def test_vegan_restaurants(forecast):
    result = get_options(
        forecast,
        dietary_preferences=("vegan",),
    )

    assert result["restaurants"]

    assert all(
        "vegan" in item["dietary_tags"]
        for item in result["restaurants"]
    )


def test_unknown_dietary_information(forecast):
    result = get_options(forecast)

    unknown = result["unverified_restaurants"]

    assert unknown
    assert unknown[0]["dietary_match"] == "unknown"
    assert unknown[0]["restaurant_id"] == "LIS-R03"


def test_closed_restaurant_excluded(forecast):
    result = get_options(forecast, max_results=10)

    ids = [
        item["restaurant_id"]
        for item in result["restaurants"]
    ]

    assert "LIS-R04" not in ids


def test_restaurant_party_cost(forecast):
    result = get_options(forecast)

    restaurant = next(
        item for item in result["restaurants"]
        if item["restaurant_id"] == "LIS-R01"
    )

    assert restaurant["total_price_minor"] == 3600


def test_activity_party_cost(forecast):
    result = get_options(forecast, day=11)

    museum = next(
        item for item in result["activities"]
        if item["activity_id"] == "LIS-A01"
    )

    assert museum["total_price_minor"] == 3000


def test_hotel_area_priority(forecast):
    result = get_options(forecast)

    assert result["restaurants"][0]["same_area"] is True


def test_result_limit(forecast):
    result = get_options(forecast, max_results=1)

    assert len(result["activities"]) == 1
    assert len(result["restaurants"]) == 1


def test_invalid_passenger_count(forecast):
    with pytest.raises(ValueError):
        get_options(forecast, adults=0)


def test_invalid_hotel_area(forecast):
    with pytest.raises(ValueError):
        get_options(forecast, hotel_area="invalid")


def test_invalid_dining_time(forecast):
    with pytest.raises(ValueError):
        get_options(
            forecast,
            dining_start=datetime(
                2027, 3, 10, 9, tzinfo=TZ
            ),
        )


def test_multiple_dietary_preferences():
    result = check_dietary_match(
        ["vegetarian", "vegan", "low_carb"],
        ("vegetarian", "low_carb"),
    )

    assert result == "verified"


def test_dietary_mismatch():
    result = check_dietary_match(
        ["vegetarian"],
        ("vegan",),
    )

    assert result == "not_matched"


def test_dietary_normalization():
    assert normalize_tag("Low Carb") == "low_carb"
    assert normalize_tag("GLUTEN-FREE") == "gluten_free"


def test_closing_time_validation():
    result = is_open(
        "09:00",
        "18:00",
        datetime(2027, 3, 10, 17, 30, tzinfo=TZ),
        60,
    )

    assert result is False


def test_madrid_local_options():
    madrid_tz = ZoneInfo("Europe/Madrid")

    forecast = get_fixture_forecast(
        "madrid",
        date(2027, 4, 14),
        date(2027, 4, 17),
    )

    result = search_local_options(
        city_id="madrid",
        hotel_area="center",
        adults=2,
        activity_start=datetime(
            2027, 4, 15, 10, tzinfo=madrid_tz
        ),
        dining_start=datetime(
            2027, 4, 15, 19, tzinfo=madrid_tz
        ),
        forecast=forecast,
        dietary_preferences=("vegetarian",),
    )

    assert result["activities"]
    assert result["restaurants"]

    assert all(
        item["type"] == "indoor"
        for item in result["activities"]
    )


def test_forecast_destination_mismatch(forecast):
    with pytest.raises(ValueError):
        get_options(forecast, city_id="madrid")


def test_travel_gap_enforcement(forecast):
    result = get_options(
        forecast,
        dining_start=datetime(
            2027, 3, 10, 11, tzinfo=TZ
        ),
        travel_gap_minutes=30,
    )

    assert result["activities"] == []


def test_source_references(forecast):
    result = get_options(forecast)

    assert result["activities"]
    assert result["restaurants"]

    for item in result["activities"] + result["restaurants"]:
        assert item["source"] == "synthetic_fixture"
        assert item["catalog_reference"]
        assert item["checked_at"]
