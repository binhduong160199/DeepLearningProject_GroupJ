"""Weather forecast tool for the Local Logistics Agent."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Literal

import httpx
from pydantic import BaseModel

from app.tools.transfers import load_catalog


WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"


class HourlyWeather(BaseModel):
    timestamp: datetime
    temperature_c: float
    precipitation_probability: int
    weather_code: int


class ForecastResult(BaseModel):
    destination_city_id: str
    status: Literal["available", "partial", "unavailable"]
    source: str
    retrieved_at: datetime
    hourly: tuple[HourlyWeather, ...] = ()
    missing_dates: tuple[date, ...] = ()
    reason: str | None = None


def get_weather_forecast(
    city_id: str,
    start_date: date,
    end_date: date,
) -> ForecastResult:
    """Retrieve hourly weather data from Open-Meteo."""

    if end_date < start_date:
        raise ValueError("Invalid forecast date range")

    if (end_date - start_date).days > 365:
        raise ValueError("Date range exceeds one year")

    destination = load_catalog(city_id, "destinations")
    coordinates = destination["coordinates"]
    tz = ZoneInfo(destination["timezone"])

    now = datetime.now(timezone.utc)
    today = now.astimezone(tz).date()

    requested_dates = tuple(
        start_date + timedelta(days=i)
        for i in range((end_date - start_date).days + 1)
    )

    def unavailable(reason: str) -> ForecastResult:
        return ForecastResult(
            destination_city_id=city_id,
            status="unavailable",
            source="open-meteo",
            retrieved_at=now,
            missing_dates=requested_dates,
            reason=reason,
        )

    first_day = max(start_date, today)
    last_day = min(end_date, today + timedelta(days=15))

    if first_day > last_day:
        return unavailable("outside_forecast_range")

    params = {
        "latitude": coordinates["latitude"],
        "longitude": coordinates["longitude"],
        "hourly": (
            "temperature_2m,"
            "precipitation_probability,"
            "weather_code"
        ),
        "timezone": destination["timezone"],
        "timeformat": "unixtime",
        "start_date": first_day.isoformat(),
        "end_date": last_day.isoformat(),
    }

    try:
        response = httpx.get(
            WEATHER_API_URL,
            params=params,
            timeout=10.0,
        )

        response.raise_for_status()
        data = response.json()
        hourly_data = data["hourly"]

        records = []

        for timestamp, temp, rain, code in zip(
            hourly_data["time"],
            hourly_data["temperature_2m"],
            hourly_data["precipitation_probability"],
            hourly_data["weather_code"],
            strict=True,
        ):
            if None in (timestamp, temp, rain, code):
                continue

            local_time = datetime.fromtimestamp(timestamp, tz)

            if not first_day <= local_time.date() <= last_day:
                continue

            if not 0 <= rain <= 100:
                continue

            records.append(
                HourlyWeather(
                    timestamp=local_time,
                    temperature_c=temp,
                    precipitation_probability=rain,
                    weather_code=code,
                )
            )

    except httpx.TimeoutException:
        return unavailable("weather_api_timeout")

    except httpx.HTTPError:
        return unavailable("weather_api_error")

    except (KeyError, ValueError, TypeError, OverflowError):
        return unavailable("invalid_weather_response")

    if not records:
        return unavailable("missing_weather_data")

    recorded_hours = {
        int(record.timestamp.timestamp())
        for record in records
    }

    incomplete_dates = []

    for day in requested_dates:
        day_start = datetime(
            day.year, day.month, day.day, tzinfo=tz
        )

        day_end = day_start + timedelta(days=1)

        expected_hours = set(
            range(
                int(day_start.timestamp()),
                int(day_end.timestamp()),
                3600,
            )
        )

        if not expected_hours.issubset(recorded_hours):
            incomplete_dates.append(day)

    return ForecastResult(
        destination_city_id=city_id,
        status="partial" if incomplete_dates else "available",
        source="open-meteo",
        retrieved_at=now,
        hourly=tuple(records),
        missing_dates=tuple(incomplete_dates),
    )


def get_fixture_forecast(
    city_id: str,
    start_date: date,
    end_date: date,
) -> ForecastResult:
    """Return deterministic synthetic weather for offline testing."""

    if end_date < start_date:
        raise ValueError("Invalid forecast date range")

    if (end_date - start_date).days > 365:
        raise ValueError("Date range exceeds one year")

    destination = load_catalog(city_id, "destinations")
    tz = ZoneInfo(destination["timezone"])

    forecast_data = {
        "lisbon": {
            "2027-03-10": (19.0, 10, 1),
            "2027-03-11": (16.0, 85, 61),
            "2027-03-12": (21.0, 15, 2),
            "2027-03-13": (18.0, 30, 3),
            "2027-03-25": (20.0, 20, 1),
            "2027-03-26": (17.0, 70, 61),
            "2027-03-27": (22.0, 10, 0),
            "2027-03-28": (21.0, 15, 1),
        },
        "madrid": {
            "2027-04-14": (23.0, 10, 0),
            "2027-04-15": (18.0, 80, 61),
            "2027-04-16": (24.0, 5, 0),
            "2027-04-17": (22.0, 20, 2),
        },
        "paris": {
            "2027-05-12": (18.0, 20, 2),
            "2027-05-13": (16.0, 85, 61),
            "2027-05-14": (20.0, 15, 1),
            "2027-05-15": (18.0, 10, 2),
        },
        "rome": {
            "2027-06-09": (25.0, 10, 1),
            "2027-06-10": (27.0, 5, 0),
            "2027-06-11": (26.0, 10, 1),
            "2027-06-12": (24.0, 20, 2),
        },
        "barcelona": {
            "2027-05-26": (21.0, 15, 2),
            "2027-05-27": (23.0, 10, 0),
            "2027-05-28": (24.0, 5, 1),
            "2027-05-29": (22.0, 15, 2),
        },
        "amsterdam": {
            "2027-05-05": (16.0, 35, 3),
            "2027-05-06": (14.0, 80, 61),
            "2027-05-07": (17.0, 20, 2),
            "2027-05-08": (18.0, 10, 1),
        },
        "berlin": {
            "2027-06-16": (22.0, 15, 2),
            "2027-06-17": (25.0, 5, 0),
            "2027-06-18": (23.0, 20, 2),
            "2027-06-19": (22.0, 30, 3),
        },
        "vienna": {
            "2027-06-23": (24.0, 15, 2),
            "2027-06-24": (21.0, 85, 61),
            "2027-06-25": (25.0, 10, 1),
            "2027-06-26": (24.0, 15, 2),
        },
        "athens": {
            "2027-07-07": (29.0, 10, 1),
            "2027-07-08": (31.0, 5, 0),
            "2027-07-09": (30.0, 5, 0),
            "2027-07-10": (29.0, 10, 1),
        },
    }

    records = []
    missing_dates = []

    for i in range((end_date - start_date).days + 1):
        day = start_date + timedelta(days=i)
        values = forecast_data.get(city_id, {}).get(day.isoformat())

        if values is None:
            missing_dates.append(day)
            continue

        temperature, rain, code = values

        start = datetime(
            day.year, day.month, day.day, tzinfo=tz
        )

        end = start + timedelta(days=1)

        for timestamp in range(
            int(start.timestamp()),
            int(end.timestamp()),
            3600,
        ):
            records.append(
                HourlyWeather(
                    timestamp=datetime.fromtimestamp(timestamp, tz),
                    temperature_c=temperature,
                    precipitation_probability=rain,
                    weather_code=code,
                )
            )

    if not records:
        status = "unavailable"
    elif missing_dates:
        status = "partial"
    else:
        status = "available"

    return ForecastResult(
        destination_city_id=city_id,
        status=status,
        source="fixture",
        retrieved_at=datetime(
            2027, 3, 1, 12, 0, tzinfo=timezone.utc
        ),
        hourly=tuple(records),
        missing_dates=tuple(missing_dates),
        reason="missing_weather_data" if not records else None,
    )


def recommend_activity_type(
    forecast: ForecastResult,
    start_time: datetime,
    end_time: datetime,
    rain_threshold: int = 60,
) -> str:
    """Recommend activity type using the requested time window."""

    if start_time.utcoffset() is None or end_time.utcoffset() is None:
        raise ValueError("Timezone-aware timestamps required")

    if end_time.timestamp() <= start_time.timestamp():
        raise ValueError("Invalid activity window")

    if not 0 <= rain_threshold <= 100:
        raise ValueError("Invalid rain threshold")

    expected_hours = set(
        range(
            int(start_time.timestamp() // 3600) * 3600,
            int(end_time.timestamp()),
            3600,
        )
    )

    weather_by_hour = {
        int(item.timestamp.timestamp()): item
        for item in forecast.hourly
    }

    if not expected_hours.issubset(weather_by_hour):
        return "conditional"

    max_rain = max(
        weather_by_hour[hour].precipitation_probability
        for hour in expected_hours
    )

    if max_rain >= rain_threshold:
        return "indoor"

    return "outdoor"
