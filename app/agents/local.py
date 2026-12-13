"""Local Logistics Agent for travel itinerary planning."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contracts import (
    TripRequest,
    SearchResult,
    LocalPlan,
)

from app.agents.local_choice import rank_options
from app.model_client import ModelClient
from app.telemetry import observe
from app.tools.transfers import (
    find_airport_transfer,
    load_catalog,
)
from app.tools.weather import (
    get_weather_forecast,
    get_fixture_forecast,
)
from app.tools.local_options import search_local_options


def local(
    request: TripRequest,
    search_result: SearchResult,
    *,
    weather_mode: str = "fixture",
    client: ModelClient | None = None,
    model_timeout: float = 5.0,
) -> tuple[LocalPlan, ...]:
    """Build local plans for flight and hotel combinations."""

    if request.request_id != search_result.request_id:
        raise ValueError("Request ID mismatch")

    if request.revision != search_result.revision:
        raise ValueError("Request revision mismatch")

    if not search_result.flights or not search_result.hotels:
        return ()

    if weather_mode not in {"fixture", "live"}:
        raise ValueError("Unsupported weather mode")

    from app.workflow import MAX_OFFERS_PER_TYPE, MAX_CANDIDATES
    if (max(len(search_result.flights), len(search_result.hotels)) > MAX_OFFERS_PER_TYPE
            or len(search_result.flights) * len(search_result.hotels) > MAX_CANDIDATES):
        raise ValueError("Search exceeds shared candidate limits")
    city_id = request.destination_city_id

    destination = load_catalog(city_id, "destinations")
    tz = ZoneInfo(destination["timezone"])

    if request.destination_iata not in destination["airport_codes"]:
        raise ValueError("Airport destination mismatch")

    with observe("tool.get_weather_forecast") as span:
        span.set_attribute("agent.name", "local_logistics")
        span.set_attribute("provider.mode", weather_mode)

        weather_provider = (
            get_fixture_forecast
            if weather_mode == "fixture"
            else get_weather_forecast
        )

        forecast = weather_provider(
            city_id,
            request.outbound_date,
            request.return_date,
        )

        span.set_attribute("weather.status", forecast.status)

    plans = []
    transfer_cache = {}
    options_cache = {}

    def transfer(area, flight_time, direction, cutoff=None):

        key = (area, flight_time, direction, cutoff)

        if key not in transfer_cache:
            with observe("tool.find_airport_transfer") as span:
                span.set_attribute("agent.name", "local_logistics")
                span.set_attribute("transfer.direction", direction)

                result = find_airport_transfer(
                    city_id=city_id,
                    hotel_area=area,
                    flight_time=flight_time,
                    adults=request.adults,
                    direction=direction,
                    transport_preference=request.transport_preference,
                    latest_check_in_at=cutoff,
                )

                span.set_attribute(
                    "transfer.outcome",
                    result[1] or "success",
                )

                transfer_cache[key] = result

        return transfer_cache[key]

    for flight in search_result.flights:

        if (flight.outbound[-1].destination_iata != request.destination_iata
                or flight.inbound[0].origin_iata != request.destination_iata):
            raise ValueError("Flight airport mismatch")
        arrival = flight.outbound[-1].arrival_at
        departure = flight.inbound[0].departure_at

        for hotel in search_result.hotels:

            reasons = []
            options = {}
            estimate = None
            activities = ()
            dining_options = ()

            if hotel.capacity < request.adults:
                reasons.append("insufficient_hotel_capacity")

            inbound, inbound_error = transfer(
                hotel.hotel_area,
                arrival,
                "inbound",
                hotel.latest_check_in_at,
            )

            outbound, outbound_error = transfer(
                hotel.hotel_area,
                departure,
                "outbound",
            )

            if inbound_error:
                reasons.append(inbound_error)

            if outbound_error:
                reasons.append(outbound_error)

            if inbound and outbound and inbound.arrival_at >= outbound.ready_at:
                reasons.append("no_stay_window")
            if inbound and outbound and not reasons:

                first_day = (
                    inbound.arrival_at.astimezone(tz).date()
                    + timedelta(days=int(inbound.arrival_at.astimezone(tz).hour >= 10))
                )

                activity_start = datetime.combine(
                    first_day,
                    time(10, 0),
                    tzinfo=tz,
                )

                dining_start = datetime.combine(
                    first_day,
                    time(19, 0),
                    tzinfo=tz,
                )

                dining_end = dining_start + timedelta(hours=1)

                if dining_end <= outbound.ready_at:

                    key = (hotel.hotel_area, first_day)

                    if key not in options_cache:

                        with observe("tool.search_local_options") as span:
                            span.set_attribute(
                                "agent.name",
                                "local_logistics",
                            )

                            options_cache[key] = search_local_options(
                                city_id=city_id,
                                hotel_area=hotel.hotel_area,
                                adults=request.adults,
                                activity_start=activity_start,
                                dining_start=dining_start,
                                forecast=forecast,
                                dietary_preferences=(
                                    request.dietary_preferences
                                ),
                            )

                        if client is not None:
                            options_cache[key] = rank_options(options_cache[key], client, model_timeout)

                    options = options_cache[key]

                    activities = tuple(
                        item["activity_id"]
                        for item in options["activities"]
                    )

                    dining_options = tuple(
                        item["restaurant_id"]
                        for item in options["restaurants"]
                    )

                    if activities and dining_options:
                        estimate = sum(options[group][0]["total_price_minor"]
                                       for group in ("activities", "restaurants"))

            evidence = {
                "forecast_source": forecast.source,
                "forecast_retrieved_at": forecast.retrieved_at.isoformat(),
                "missing_dates": [d.isoformat() for d in forecast.missing_dates],
                "weather_reason": forecast.reason,
                "transfer_source": load_catalog(city_id, "transfers")["catalog_reference"],
                "inbound_failure": inbound_error,
                "outbound_failure": outbound_error,
                "public_only": request.transport_preference == "public_only",
                "options": options,
            }
            if options:
                evidence["activity_hours"] = [
                    h.model_dump(mode="json") for h in forecast.hourly
                    if activity_start <= h.timestamp < activity_start + timedelta(
                        minutes=max((a["duration_minutes"] for a in options["activities"]), default=0)
                    )
                ]
            plan = LocalPlan(
                local_evidence=evidence,
                estimated_extras_minor=estimate,
                budget_allowance_minor=request.food_activity_allowance_minor,
                ranking_status=options.get("ranking_status", "not_requested"),
                request_id=request.request_id,
                revision=request.revision,
                flight_id=flight.flight_id,
                hotel_id=hotel.hotel_id,
                inbound=inbound,
                outbound=outbound,
                weather_status=forecast.status,
                activities=activities,
                dining_options=dining_options,
                reason_codes=tuple(dict.fromkeys(reasons)),
            )

            plans.append(plan)

    return tuple(plans)
