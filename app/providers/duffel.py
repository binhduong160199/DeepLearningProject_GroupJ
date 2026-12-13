"""Duffel test-mode flight offer provider with bounded retries and strict normalization."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from app.contracts import FlightOffer, FlightSegment, PriceLine, SourceRef
from app.tools.flights import (
    FlightProvider,
    FlightSearchArgs,
    FlightSearchResult,
    UnresolvedTimeError,
    build_baggage_price_line,
    is_offer_expired,
    resolve_airport_datetime,
)

DUFFEL_BASE_URL = "https://api.duffel.com"
DUFFEL_VERSION = "v2"
TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


def _decimal_to_minor(raw_amount: str) -> int:
    try:
        dec = Decimal(str(raw_amount))
    except InvalidOperation as error:
        raise ValueError(f"Invalid monetary amount: {raw_amount!r}") from error
    scaled = dec * Decimal(100)
    if scaled != scaled.to_integral_value() or scaled < 0:
        raise ValueError(f"Monetary amount cannot be represented in integer EUR cents: {raw_amount!r}")
    return int(scaled)


def _validate_base_url(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("Use an HTTPS Duffel base URL, or HTTP for a local test endpoint.")
    return base_url.rstrip("/")


def build_duffel_offer_request_payload(args: FlightSearchArgs) -> dict[str, Any]:
    """Build the Duffel Offer Requests API payload with outbound and reversed return slices."""
    return {
        "data": {
            "slices": [
                {
                    "origin": args.origin_iata,
                    "destination": args.destination_iata,
                    "departure_date": args.outbound_date.isoformat(),
                },
                {
                    "origin": args.destination_iata,
                    "destination": args.origin_iata,
                    "departure_date": args.return_date.isoformat(),
                },
            ],
            "passengers": [{"type": "adult"} for _ in range(args.adults)],
            "cabin_class": args.cabin,
        }
    }


def _extract_included_carry_on(slices: list[dict[str, Any]]) -> int | None:
    """Return the minimum included carry-on bags per passenger across all segments, or None if unknown."""
    per_segment_mins: list[int] = []
    for slc in slices:
        for seg in slc.get("segments", ()):
            passengers = seg.get("passengers")
            if not passengers:
                return None
            counts: list[int] = []
            for pax in passengers:
                baggages = pax.get("baggages")
                if baggages is None:
                    return None
                qty = sum(
                    int(bag.get("quantity", 0))
                    for bag in baggages
                    if bag.get("type") == "carry_on"
                )
                counts.append(qty)
            if not counts:
                return None
            per_segment_mins.append(min(counts))
    return min(per_segment_mins) if per_segment_mins else None


def _extract_carry_on_fee_per_traveler_minor(offer: dict[str, Any]) -> int | None:
    """Find a EUR carry-on baggage service in Duffel available_services and return per-traveler cents."""
    for service in offer.get("available_services") or ():
        if service.get("type") != "baggage":
            continue
        metadata = service.get("metadata") or {}
        if metadata.get("type") != "carry_on":
            continue
        if service.get("total_currency") != "EUR":
            continue
        raw_amount = service.get("total_amount")
        if raw_amount is None:
            continue
        try:
            service_minor = _decimal_to_minor(str(raw_amount))
        except ValueError:
            continue
        passenger_ids = service.get("passenger_ids") or []
        covered_pax = max(len(passenger_ids), 1)
        if service_minor % covered_pax != 0:
            continue
        return service_minor // covered_pax
    return None


def _parse_duffel_segments(
    raw_segments: list[dict[str, Any]],
    *,
    airport_timezones: dict[str, str] | None,
) -> tuple[FlightSegment, ...]:
    if not raw_segments:
        raise ValueError("Duffel slice contained no segments.")
    segments: list[FlightSegment] = []
    for seg in raw_segments:
        origin = seg["origin"]["iata_code"]
        destination = seg["destination"]["iata_code"]
        departure = resolve_airport_datetime(
            seg["departing_at"], origin, airport_timezones=airport_timezones
        )
        arrival = resolve_airport_datetime(
            seg["arriving_at"], destination, airport_timezones=airport_timezones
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


def normalize_duffel_response(
    body: dict[str, Any],
    args: FlightSearchArgs,
    *,
    now: datetime | None = None,
    airport_timezones: dict[str, str] | None = None,
) -> FlightSearchResult:
    """Normalize a Duffel Offer Requests response into FlightOffer records tagged as sandbox."""
    reference_now = now if now is not None else datetime.now(timezone.utc)
    data = body.get("data")
    if not isinstance(data, dict):
        return FlightSearchResult(
            status="provider_error",
            detail="Duffel response payload was malformed.",
            provider_mode="sandbox",
        )

    raw_offers = data.get("offers")
    if not raw_offers:
        return FlightSearchResult(
            status="no_offers",
            detail="Duffel returned no flight offers for this route and dates.",
            provider_mode="sandbox",
        )

    normalized: list[FlightOffer] = []
    expired_count = 0
    unsupported_currency_count = 0
    unresolved_time_count = 0

    for offer in raw_offers:
        currency = offer.get("total_currency")
        if currency != "EUR":
            unsupported_currency_count += 1
            continue

        expires_at: datetime | None = None
        raw_expires = offer.get("expires_at")
        if raw_expires is not None:
            try:
                expires_at = datetime.fromisoformat(str(raw_expires).replace("Z", "+00:00"))
            except ValueError:
                unresolved_time_count += 1
                continue
            if expires_at.tzinfo is None:
                unresolved_time_count += 1
                continue
            if expires_at <= reference_now:
                expired_count += 1
                continue

        slices = offer.get("slices") or []
        if len(slices) != 2:
            continue

        try:
            outbound = _parse_duffel_segments(
                slices[0].get("segments", []), airport_timezones=airport_timezones
            )
            inbound = _parse_duffel_segments(
                slices[1].get("segments", []), airport_timezones=airport_timezones
            )
            party_fare_minor = _decimal_to_minor(str(offer["total_amount"]))
        except (UnresolvedTimeError, KeyError, ValueError, TypeError):
            unresolved_time_count += 1
            continue

        provider_offer_id = str(offer["id"])
        flight_id = provider_offer_id
        source = SourceRef(
            kind="sandbox",
            reference=f"duffel:{provider_offer_id}",
            retrieved_at=reference_now,
            expires_at=expires_at,
        )

        included_carry_on = _extract_included_carry_on(slices)
        fee_per_traveler = _extract_carry_on_fee_per_traveler_minor(offer)
        fare_line = PriceLine(
            line_id=f"{flight_id}:flight",
            category="flight",
            amount_minor=party_fare_minor,
            source=source,
        )
        baggage_line = build_baggage_price_line(
            flight_id,
            adults=args.adults,
            requested_carry_on=args.carry_on_per_person,
            included_carry_on=included_carry_on,
            fee_per_traveler_minor=fee_per_traveler,
            source=source,
            unknown_reason="duffel_carry_on_fee_unknown",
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
                included_carry_on_per_person=included_carry_on,
            )
        )

    if normalized:
        return FlightSearchResult(
            status="ok",
            offers=tuple(normalized),
            provider_mode="sandbox",
        )
    if expired_count and not unsupported_currency_count:
        return FlightSearchResult(
            status="expired_offers",
            detail="All Duffel flight offers have expired; search again for fresh quotes.",
            provider_mode="sandbox",
        )
    if unsupported_currency_count and not expired_count:
        return FlightSearchResult(
            status="unsupported_currency",
            detail="Duffel offers were not quoted in EUR.",
            provider_mode="sandbox",
        )
    if expired_count and unsupported_currency_count:
        return FlightSearchResult(
            status="expired_offers",
            detail="No valid EUR Duffel offers remain (offers were expired or non-EUR).",
            provider_mode="sandbox",
        )
    if unresolved_time_count:
        return FlightSearchResult(
            status="unavailable",
            detail="Duffel offers contained unresolved timestamps.",
            provider_mode="sandbox",
        )
    return FlightSearchResult(
        status="no_offers",
        detail="No usable Duffel offers returned.",
        provider_mode="sandbox",
    )


class DuffelFlightProvider:
    """Duffel test-mode adapter with connect/read limits and bounded transient retries."""

    mode: Literal["sandbox"] = "sandbox"

    def __init__(
        self,
        *,
        access_token: str | None = None,
        http: httpx.Client | None = None,
        base_url: str = DUFFEL_BASE_URL,
        connect_timeout: float = 5.0,
        read_timeout: float = 15.0,
        max_retries: int = 2,
        retry_delay: float = 0.25,
        airport_timezones: dict[str, str] | None = None,
    ):
        token = access_token if access_token is not None else os.getenv("DUFFEL_ACCESS_TOKEN", "").strip()
        if not token:
            raise ValueError("Configure DUFFEL_ACCESS_TOKEN for Duffel test mode.")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative.")
        self._token = token
        self._http = http
        self._endpoint = _validate_base_url(base_url) + "/air/offer_requests"
        self._timeout = httpx.Timeout(
            connect=connect_timeout, read=read_timeout, write=10.0, pool=5.0
        )
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._airport_timezones = airport_timezones

    def search(
        self, args: FlightSearchArgs, *, now: datetime | None = None
    ) -> FlightSearchResult:
        payload = build_duffel_offer_request_payload(args)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Duffel-Version": DUFFEL_VERSION,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        attempts = self._max_retries + 1
        last_timeout = False
        last_status_code: int | None = None

        def _execute(client: httpx.Client) -> FlightSearchResult:
            nonlocal last_timeout, last_status_code
            for attempt in range(attempts):
                try:
                    response = client.post(
                        self._endpoint,
                        params={"return_offers": "true"},
                        headers=headers,
                        json=payload,
                        timeout=self._timeout,
                        follow_redirects=False,
                    )
                except httpx.TimeoutException:
                    last_timeout = True
                    if attempt + 1 < attempts and self._retry_delay > 0:
                        time.sleep(self._retry_delay)
                    continue
                except httpx.RequestError:
                    last_timeout = False
                    if attempt + 1 < attempts and self._retry_delay > 0:
                        time.sleep(self._retry_delay)
                    continue

                if response.status_code in TRANSIENT_HTTP_STATUSES:
                    last_status_code = response.status_code
                    last_timeout = False
                    if attempt + 1 < attempts and self._retry_delay > 0:
                        time.sleep(self._retry_delay)
                    continue

                if response.status_code >= 400:
                    return FlightSearchResult(
                        status="provider_error",
                        detail=f"Duffel returned HTTP {response.status_code}.",
                        provider_mode=self.mode,
                    )

                try:
                    body = response.json()
                except ValueError:
                    return FlightSearchResult(
                        status="provider_error",
                        detail="Duffel returned non-JSON content.",
                        provider_mode=self.mode,
                    )
                return normalize_duffel_response(
                    body, args, now=now, airport_timezones=self._airport_timezones
                )

            if last_timeout:
                return FlightSearchResult(
                    status="timeout",
                    detail=f"Duffel timed out after {attempts} attempt(s).",
                    provider_mode=self.mode,
                )
            if last_status_code is not None:
                return FlightSearchResult(
                    status="provider_error",
                    detail=f"Duffel failed with transient HTTP {last_status_code} after {attempts} attempt(s).",
                    provider_mode=self.mode,
                )
            return FlightSearchResult(
                status="provider_error",
                detail=f"Duffel could not be reached after {attempts} attempt(s).",
                provider_mode=self.mode,
            )

        if self._http is not None:
            return _execute(self._http)
        with httpx.Client() as client:
            return _execute(client)


def refresh_if_expired(
    offer: FlightOffer,
    args: FlightSearchArgs,
    provider: FlightProvider,
    *,
    now: datetime | None = None,
) -> tuple[bool, FlightSearchResult]:
    """Check whether an offer has expired and re-search so the Coordinator can re-approve fresh quotes."""
    if not is_offer_expired(offer, now=now):
        return False, FlightSearchResult(
            status="ok",
            offers=(offer,),
            provider_mode=provider.mode,
        )
    refreshed = provider.search(args, now=now)
    return True, refreshed
