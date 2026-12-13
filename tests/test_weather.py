"""Unit tests for weather forecasting and activity recommendations."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import patch

import httpx
import pytest

from app.tools.weather import (
    get_weather_forecast,
    get_fixture_forecast,
    recommend_activity_type,
)


TZ = ZoneInfo("Europe/Lisbon")


def test_lisbon_forecast_available():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 13),
    )

    assert result.status == "available"
    assert result.source == "fixture"
    assert len(result.hourly) == 96


def test_madrid_forecast_available():
    result = get_fixture_forecast(
        "madrid",
        date(2027, 4, 14),
        date(2027, 4, 17),
    )

    assert result.status == "available"
    assert len(result.hourly) == 96


def test_partial_forecast():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 14),
    )

    assert result.status == "partial"
    assert date(2027, 3, 14) in result.missing_dates


def test_unavailable_forecast():
    result = get_fixture_forecast(
        "lisbon",
        date(2028, 1, 1),
        date(2028, 1, 3),
    )

    assert result.status == "unavailable"
    assert len(result.hourly) == 0


def test_rainy_day_indoor():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 11),
        date(2027, 3, 11),
    )

    recommendation = recommend_activity_type(
        result,
        datetime(2027, 3, 11, 10, tzinfo=TZ),
        datetime(2027, 3, 11, 14, tzinfo=TZ),
    )

    assert recommendation == "indoor"


def test_sunny_day_outdoor():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 10),
    )

    recommendation = recommend_activity_type(
        result,
        datetime(2027, 3, 10, 10, tzinfo=TZ),
        datetime(2027, 3, 10, 14, tzinfo=TZ),
    )

    assert recommendation == "outdoor"


def test_missing_weather_conditional():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 14),
        date(2027, 3, 14),
    )

    recommendation = recommend_activity_type(
        result,
        datetime(2027, 3, 14, 10, tzinfo=TZ),
        datetime(2027, 3, 14, 14, tzinfo=TZ),
    )

    assert recommendation == "conditional"


def test_invalid_date_range():
    with pytest.raises(ValueError):
        get_fixture_forecast(
            "lisbon",
            date(2027, 3, 15),
            date(2027, 3, 10),
        )


def test_invalid_activity_window():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 10),
    )

    with pytest.raises(ValueError):
        recommend_activity_type(
            result,
            datetime(2027, 3, 10, 15, tzinfo=TZ),
            datetime(2027, 3, 10, 10, tzinfo=TZ),
        )


def test_forecast_outside_live_range():
    future = datetime.now(TZ).date() + timedelta(days=100)

    result = get_weather_forecast(
        "lisbon", future, future
    )

    assert result.status == "unavailable"
    assert result.reason == "outside_forecast_range"


@patch("app.tools.weather.httpx.get")
def test_weather_api_timeout(mock_get):
    mock_get.side_effect = httpx.ReadTimeout("Timeout")

    today = datetime.now(TZ).date()
    result = get_weather_forecast("lisbon", today, today)

    assert result.status == "unavailable"
    assert result.reason == "weather_api_timeout"


@patch("app.tools.weather.httpx.get")
def test_weather_api_connection_error(mock_get):
    mock_get.side_effect = httpx.ConnectError("Connection failed")

    today = datetime.now(TZ).date()
    result = get_weather_forecast("lisbon", today, today)

    assert result.status == "unavailable"
    assert result.reason == "weather_api_error"


@patch("app.tools.weather.httpx.get")
def test_invalid_api_response(mock_get):
    mock_get.return_value.json.return_value = {}

    today = datetime.now(TZ).date()
    result = get_weather_forecast("lisbon", today, today)

    assert result.status == "unavailable"
    assert result.reason == "invalid_weather_response"


def test_daylight_saving_time():
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 28),
        date(2027, 3, 28),
    )

    assert result.status == "available"
    assert len(result.hourly) == 23


@pytest.mark.parametrize(
    "rain, expected",
    [
        (59, "outdoor"),
        (60, "indoor"),
        (61, "indoor"),
    ],
)
def test_rain_threshold(rain, expected):
    result = get_fixture_forecast(
        "lisbon",
        date(2027, 3, 10),
        date(2027, 3, 10),
    )

    for hour in result.hourly:
        hour.precipitation_probability = rain

    recommendation = recommend_activity_type(
        result,
        datetime(2027, 3, 10, 10, tzinfo=TZ),
        datetime(2027, 3, 10, 14, tzinfo=TZ),
    )

    assert recommendation == expected
