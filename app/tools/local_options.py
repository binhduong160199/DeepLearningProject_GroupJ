"""Local activity and restaurant recommendation tool."""

import json
from datetime import datetime, timedelta, time
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from app.tools.transfers import load_catalog
from app.tools.weather import (
    ForecastResult,
    recommend_activity_type,
)


DATA_DIR = Path(__file__).resolve().parents[2] / "data"


@lru_cache(maxsize=16)
def load_local_catalog(city_id: str, category: str) -> dict:
    """Load a local catalog from a supported destination."""

    destination = load_catalog(city_id, "destinations")

    if category not in {"activities", "dining"}:
        raise ValueError("Unsupported catalog category")

    path = DATA_DIR / category / f"{city_id}.json"

    with path.open(encoding="utf-8-sig") as file:
        catalog = json.load(file)

    if catalog["destination_city_id"] != destination["destination_city_id"]:
        raise ValueError("Destination mismatch")

    return catalog


def is_open(
    opening_time: str,
    closing_time: str,
    visit_start: datetime,
    duration_minutes: int,
) -> bool:
    """Check whether the entire visit fits opening hours."""

    opening = datetime.combine(
        visit_start.date(),
        time.fromisoformat(opening_time),
        tzinfo=visit_start.tzinfo,
    )

    closing = datetime.combine(
        visit_start.date(),
        time.fromisoformat(closing_time),
        tzinfo=visit_start.tzinfo,
    )

    if closing <= opening:
        closing += timedelta(days=1)

        if visit_start < opening:
            opening -= timedelta(days=1)
            closing -= timedelta(days=1)

    visit_end = visit_start + timedelta(minutes=duration_minutes)

    return opening <= visit_start and visit_end <= closing


def normalize_tag(value: str) -> str:
    """Normalize dietary preference labels."""

    return value.strip().lower().replace("-", "_").replace(" ", "_")


def check_dietary_match(
    dietary_tags: list[str] | None,
    preferences: tuple[str, ...],
) -> str:
    """Evaluate dietary compatibility using catalog evidence."""

    if not preferences:
        return "not_required"

    if dietary_tags is None:
        return "unknown"

    available = {normalize_tag(tag) for tag in dietary_tags}
    required = {normalize_tag(tag) for tag in preferences}

    if required.issubset(available):
        return "verified"

    return "not_matched"


def search_local_options(
    city_id: str,
    hotel_area: str,
    adults: int,
    activity_start: datetime,
    dining_start: datetime,
    forecast: ForecastResult,
    dietary_preferences: tuple[str, ...] = (),
    max_results: int = 3,
    travel_gap_minutes: int = 30,
) -> dict:
    """Find weather-aware activities and compatible restaurants."""

    if adults < 1:
        raise ValueError("At least one adult is required")

    if max_results < 1:
        raise ValueError("Invalid result limit")

    if travel_gap_minutes < 0:
        raise ValueError("Invalid travel gap")

    if activity_start.utcoffset() is None:
        raise ValueError("Activity time must include timezone")

    if dining_start.utcoffset() is None:
        raise ValueError("Dining time must include timezone")

    if forecast.destination_city_id != city_id:
        raise ValueError("Forecast destination mismatch")

    destination = load_catalog(city_id, "destinations")

    if hotel_area not in destination["hotel_areas"]:
        raise ValueError("Unknown hotel area")

    tz = ZoneInfo(destination["timezone"])

    activity_start = activity_start.astimezone(tz)
    dining_start = dining_start.astimezone(tz)

    if dining_start <= activity_start:
        raise ValueError("Dining must follow the activity")

    activity_catalog = load_local_catalog(city_id, "activities")
    dining_catalog = load_local_catalog(city_id, "dining")

    activities = []
    restaurants = []
    unknown_restaurants = []

    for item in activity_catalog["activities"]:

        if not item.get("opening_time") or not item.get("closing_time"):
            continue
        duration = item["duration_minutes"]

        if not is_open(
            item["opening_time"],
            item["closing_time"],
            activity_start,
            duration,
        ):
            continue

        activity_end = activity_start + timedelta(minutes=duration)

        if activity_end + timedelta(
            minutes=travel_gap_minutes
        ) > dining_start:
            continue

        weather_recommendation = recommend_activity_type(
            forecast,
            activity_start,
            activity_end,
        )

        if weather_recommendation == "indoor":
            if item["type"] != "indoor":
                continue

        weather_match = (
            item["type"] == weather_recommendation
        )

        activities.append({
            "activity_id": item["activity_id"],
            "name": item["name"],
            "area": item["area"],
            "type": item["type"],
            "start_time": activity_start.isoformat(),
            "end_time": activity_end.isoformat(),
            "duration_minutes": duration,
            "total_price_minor": (
                item["price_per_person_minor"] * adults
            ),
            "same_area": item["area"] == hotel_area,
            "weather_match": weather_match,
            "weather_recommendation": weather_recommendation,
            "conditional": weather_recommendation == "conditional",
            "source": item["source"],
            "catalog_reference": activity_catalog["catalog_reference"],
            "checked_at": item["checked_at"],
        })

    for item in dining_catalog["restaurants"]:
        if not item.get("opening_time") or not item.get("closing_time"):
            unknown_restaurants.append({"restaurant_id": item["restaurant_id"],
                                        "opening_status": "unknown", "dietary_match": "unknown",
                                        "source": item["source"]})
            continue

        if not is_open(
            item["opening_time"],
            item["closing_time"],
            dining_start,
            item["duration_minutes"],
        ):
            continue

        match = check_dietary_match(
            item["dietary_tags"],
            dietary_preferences,
        )

        if match == "not_matched":
            continue

        restaurant = {
            "restaurant_id": item["restaurant_id"],
            "name": item["name"],
            "area": item["area"],
            "start_time": dining_start.isoformat(),
            "end_time": (
                dining_start + timedelta(
                    minutes=item["duration_minutes"]
                )
            ).isoformat(),
            "dietary_tags": item["dietary_tags"],
            "dietary_match": match,
            "same_area": item["area"] == hotel_area,
            "total_price_minor": (
                item["price_per_person_minor"] * adults
            ),
            "source": item["source"],
            "catalog_reference": dining_catalog["catalog_reference"],
            "checked_at": item["checked_at"],
        }

        if match == "unknown":
            unknown_restaurants.append(restaurant)
        else:
            restaurants.append(restaurant)

    activities.sort(
        key=lambda item: (
            not item["weather_match"],
            not item["same_area"],
            item["total_price_minor"],
            item["activity_id"],
        )
    )

    restaurants.sort(
        key=lambda item: (
            not item["same_area"],
            item["total_price_minor"],
            item["restaurant_id"],
        )
    )

    selected = activities[:max_results]

    if max_results >= 2 and selected:
        conditional = [
            item for item in activities if item["conditional"]
        ]

        if conditional and all(item["conditional"] for item in activities):
            for kind in ("indoor", "outdoor"):
                if not any(item["type"] == kind for item in selected):
                    alternative = next(
                        (item for item in conditional if item["type"] == kind),
                        None,
                    )
                    if alternative:
                        selected[-1] = alternative

    return {
        "destination_city_id": city_id,
        "currency": "EUR",
        "adults": adults,
        "weather_status": forecast.status,
        "activities": selected,
        "restaurants": restaurants[:max_results],
        "unverified_restaurants": unknown_restaurants[:max_results],
        "travel_gap_minutes": travel_gap_minutes,
        "included_in_logistics_budget": False,
    }
