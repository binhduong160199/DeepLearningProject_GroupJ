"""Shared models for Member 1 and the three downstream stages."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Airport = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Money = Annotated[int, Field(strict=True, ge=0)]
Budget = Annotated[int, Field(strict=True, gt=0)]
Adults = Annotated[int, Field(strict=True, ge=1, le=4)]
Bags = Annotated[int, Field(strict=True, ge=0, le=2)]
Text = Annotated[str, Field(min_length=1)]
Transport = Literal["public_preferred", "public_only", "any"]
Repair = Literal["earlier_arrival", "late_check_in"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PreferenceProfile(Contract):
    carry_on_per_person: Bags | None = None
    hotel_requirements: tuple[Text, ...] | None = None
    dietary_preferences: tuple[Text, ...] | None = None
    transport_preference: Transport | None = None


class TripDraft(PreferenceProfile):
    origin_iata: Airport | None = None
    destination_iata: Airport | None = None
    destination_city_id: Text | None = None
    outbound_date: date | None = None
    return_date: date | None = None
    adults: Adults | None = None
    max_total_minor: Budget | None = None
    food_activity_allowance_minor: Money | None = None

    @model_validator(mode="after")
    def check_route_and_dates(self):
        if self.origin_iata and self.origin_iata == self.destination_iata:
            raise ValueError("Origin and destination airports must differ.")
        if self.outbound_date and self.return_date and self.return_date <= self.outbound_date:
            raise ValueError("Return date must be after the outbound date.")
        return self


class TripRequest(TripDraft):
    request_id: UUID
    revision: int = Field(ge=0)
    origin_iata: Airport
    destination_iata: Airport
    destination_city_id: Text
    outbound_date: date
    return_date: date
    adults: Adults
    max_total_minor: Budget
    currency: Literal["EUR"] = "EUR"
    carry_on_per_person: Bags = 0
    hotel_requirements: tuple[Text, ...] = ()
    dietary_preferences: tuple[Text, ...] = ()
    transport_preference: Transport = "any"


class SourceRef(Contract):
    kind: Literal["fixture", "catalog", "sandbox", "live", "request"]
    reference: Text
    retrieved_at: AwareDatetime
    expires_at: AwareDatetime | None = None


class PriceLine(Contract):
    line_id: Text
    category: Literal[
        "flight", "baggage", "hotel", "hotel_fee", "inbound", "outbound", "allowance"
    ]
    amount_minor: Money | None
    source: SourceRef
    unknown_reason: Text | None = None


class FlightSegment(Contract):
    origin_iata: Airport
    destination_iata: Airport
    departure_at: AwareDatetime
    arrival_at: AwareDatetime


class FlightOffer(Contract):
    flight_id: Text
    outbound: tuple[FlightSegment, ...] = Field(min_length=1)
    inbound: tuple[FlightSegment, ...] = Field(min_length=1)
    price_lines: tuple[PriceLine, ...]
    source: SourceRef
    provider_offer_id: Text | None = None
    currency: Literal["EUR"] = "EUR"
    included_carry_on_per_person: Bags | None = None


class HotelOffer(Contract):
    hotel_id: Text
    hotel_area: Text
    check_in_date: date
    check_out_date: date
    latest_check_in_at: AwareDatetime
    capacity: Adults
    amenities: tuple[Text, ...] = ()
    price_lines: tuple[PriceLine, ...]
    source: SourceRef
    currency: Literal["EUR"] = "EUR"
    check_in_policy: Text | None = None


class Handoff(Contract):
    request_id: UUID
    revision: int = Field(ge=0)


class SearchResult(Handoff):
    flights: tuple[FlightOffer, ...] = ()
    hotels: tuple[HotelOffer, ...] = ()
    statuses: dict[str, str] = Field(default_factory=dict)


class TransferPlan(Contract):
    direction: Literal["inbound", "outbound"] | None = None
    from_area: Text | None = None
    to_area: Text | None = None
    alternative: "TransferPlan | None" = None
    fallback_reason: Text | None = None
    mode: Text
    ready_at: AwareDatetime
    departure_at: AwareDatetime
    arrival_at: AwareDatetime
    price_lines: tuple[PriceLine, ...]
    origin_iata: Airport | None = None
    destination_iata: Airport | None = None


class VerifiedTiming(Contract):
    label: Text
    at: AwareDatetime


class LocalPlan(Handoff):
    local_evidence: dict = Field(default_factory=dict)
    estimated_extras_minor: Money | None = None
    budget_allowance_minor: Money | None = None
    ranking_status: Text = "not_requested"
    flight_id: Text
    hotel_id: Text
    inbound: TransferPlan | None = None
    outbound: TransferPlan | None = None
    weather_status: Literal["available", "partial", "unavailable"] = "unavailable"
    activities: tuple[Text, ...] = ()
    dining_options: tuple[Text, ...] = ()
    reason_codes: tuple[Text, ...] = ()


class CandidateVerdict(Contract):
    flight_id: Text
    hotel_id: Text
    status: Literal["verified", "infeasible", "incomplete"]
    known_subtotal_minor: Money
    total_minor: Money | None
    reason_codes: tuple[Text, ...] = ()
    price_lines: tuple[PriceLine, ...] = ()
    evidence: tuple[SourceRef, ...] = ()
    verified_times: tuple[VerifiedTiming, ...] = ()
    repair_hint: Repair | None = None


class ValidationResult(Handoff):
    verdicts: tuple[CandidateVerdict, ...] = ()
    recommended: tuple[Text, Text] | None = None
    backup: tuple[Text, Text] | None = None
    repair_hint: Repair | None = None
