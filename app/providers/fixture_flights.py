"""Offline fixture flight provider keyed by route, dates, and party size."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from app.contracts import FlightOffer, FlightSegment, PriceLine, SourceRef
from app.tools.flights import (
    FlightSearchArgs,
    FlightSearchResult,
    UnresolvedTimeError,
    build_baggage_price_line,
    resolve_airport_datetime,
)

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "flights"
DEFAULT_FIXTURE_CLOCK = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)


def fixture_filename(args: FlightSearchArgs) -> str:
    return (
        f"{args.origin_iata}_{args.destination_iata}_"
        f"{args.outbound_date.isoformat()}_{args.return_date.isoformat()}_{args.adults}.json"
    )


class FixtureFlightProvider:
    """Reproducible offline flight provider backed by JSON fixtures and a fixed clock."""

    mode: Literal["fixture"] = "fixture"

    def __init__(
        self,
        fixtures_dir: Path | None = None,
        *,
        default_clock: datetime = DEFAULT_FIXTURE_CLOCK,
        airport_timezones: dict[str, str] | None = None,
    ):
        self.fixtures_dir = fixtures_dir if fixtures_dir is not None else DEFAULT_FIXTURES_DIR
        self.default_clock = default_clock
        self.airport_timezones = airport_timezones

    def search(
        self, args: FlightSearchArgs, *, now: datetime | None = None
    ) -> FlightSearchResult:
        path = self.fixtures_dir / fixture_filename(args)
        if not path.is_file():
            return FlightSearchResult(
                status="no_offers",
                detail=f"No fixture flights for {fixture_filename(args)}.",
                provider_mode=self.mode,
            )

        payload = json.loads(path.read_text(encoding="utf-8"))
        return normalize_fixture_payload(
            payload,
            args,
            now=now if now is not None else self.default_clock,
            airport_timezones=self.airport_timezones,
        )


def _parse_segments(
    raw_segments: list[dict[str, Any]],
    *,
    airport_timezones: dict[str, str] | None,
) -> tuple[FlightSegment, ...]:
    segments: list[FlightSegment] = []
    for seg in raw_segments:
        origin = seg["origin_iata"]
        destination = seg["destination_iata"]
        departure = resolve_airport_datetime(
            seg["departure_at"], origin, airport_timezones=airport_timezones
        )
        arrival = resolve_airport_datetime(
            seg["arrival_at"], destination, airport_timezones=airport_timezones
        )
        segments.append(
            FlightSegment(
                origin_iata=origin,
                destination_iata=destination,
                departure_at=departure,
                arrival_at=arrival,
            )
        )
    return tuple(segments)


def normalize_fixture_payload(
    payload: dict[str, Any],
    args: FlightSearchArgs,
    *,
    now: datetime,
    airport_timezones: dict[str, str] | None = None,
) -> FlightSearchResult:
    """Normalize a JSON flight fixture document into FlightOffer contracts."""
    raw_offers = payload.get("offers")
    if not raw_offers:
        return FlightSearchResult(
            status="no_offers",
            detail="Fixture contains no flight offers.",
            provider_mode="fixture",
        )

    fixture_id = str(payload.get("fixture_id") or "fixture-flights")
    raw_retrieved = payload.get("retrieved_at")
    if raw_retrieved:
        retrieved_at = datetime.fromisoformat(str(raw_retrieved).replace("Z", "+00:00"))
        if retrieved_at.tzinfo is None:
            retrieved_at = retrieved_at.replace(tzinfo=timezone.utc)
    else:
        retrieved_at = now

    normalized: list[FlightOffer] = []
    expired_count = 0
    unsupported_currency_count = 0
    unresolved_time_count = 0

    for item in raw_offers:
        currency = item.get("currency", "EUR")
        if currency != "EUR":
            unsupported_currency_count += 1
            continue

        expires_at: datetime | None = None
        raw_expires = item.get("expires_at")
        if raw_expires is not None:
            expires_at = datetime.fromisoformat(str(raw_expires).replace("Z", "+00:00"))
            if expires_at.tzinfo is None:
                unresolved_time_count += 1
                continue
            if expires_at <= now:
                expired_count += 1
                continue

        try:
            outbound = _parse_segments(
                item["outbound"], airport_timezones=airport_timezones
            )
            inbound = _parse_segments(
                item["inbound"], airport_timezones=airport_timezones
            )
        except (UnresolvedTimeError, KeyError, ValueError):
            unresolved_time_count += 1
            continue

        flight_id = str(item["flight_id"])
        provider_offer_id = item.get("provider_offer_id")
        source = SourceRef(
            kind="fixture",
            reference=f"{fixture_id}:{flight_id}",
            retrieved_at=retrieved_at,
            expires_at=expires_at,
        )

        fare_line = PriceLine(
            line_id=f"{flight_id}:flight",
            category="flight",
            amount_minor=item["party_fare_minor"],
            source=source,
        )
        baggage_line = build_baggage_price_line(
            flight_id,
            adults=args.adults,
            requested_carry_on=args.carry_on_per_person,
            included_carry_on=item.get("included_carry_on_per_person"),
            fee_per_traveler_minor=item.get("carry_on_fee_per_traveler_minor"),
            source=source,
            unknown_reason=item.get("baggage_unknown_reason"),
        )

        normalized.append(
            FlightOffer(
                flight_id=flight_id,
                provider_offer_id=provider_offer_id,
                outbound=outbound,
                inbound=inbound,
                price_lines=(fare_line, baggage_line),
                source=source,
                currency="EUR",
                included_carry_on_per_person=item.get("included_carry_on_per_person"),
            )
        )

    if normalized:
        return FlightSearchResult(
            status="ok",
            offers=tuple(normalized),
            provider_mode="fixture",
        )

    if expired_count and not unsupported_currency_count:
        return FlightSearchResult(
            status="expired_offers",
            detail="All fixture flight offers have expired; a fresh search is required.",
            provider_mode="fixture",
        )
    if unsupported_currency_count and not expired_count:
        return FlightSearchResult(
            status="unsupported_currency",
            detail="Flight offers were quoted in an unsupported currency (EUR required).",
            provider_mode="fixture",
        )
    if expired_count and unsupported_currency_count:
        return FlightSearchResult(
            status="expired_offers",
            detail="No valid EUR offers remain (offers were expired or non-EUR).",
            provider_mode="fixture",
        )
    if unresolved_time_count:
        return FlightSearchResult(
            status="unavailable",
            detail="Flight offers contained unresolved timestamps.",
            provider_mode="fixture",
        )
    return FlightSearchResult(
        status="no_offers",
        detail="No usable flight offers found.",
        provider_mode="fixture",
    )
