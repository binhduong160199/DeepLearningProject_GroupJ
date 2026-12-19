"""Run deterministic single-agent and four-stage fixture evaluations."""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, perf_counter
from typing import Any, Literal
from uuid import uuid4

import httpx

from app import fixtures
from app.agents.search import ResponsesToolClient, SearchAgent, run_search
from app.contracts import (
    LocalPlan,
    PreferenceProfile,
    PriceLine,
    Repair,
    SearchResult,
    SourceRef,
    TransferPlan,
    TripRequest,
    ValidationResult,
)
from app.memory.preferences import MemoryPreferences
from app.tools.flights import FlightSearchArgs, FlightSearchResult
from app.tools.transfers import load_catalog
from app.tools.validate_itinerary import validate_itinerary
from app.workflow import build_workflow

ROOT: Path = Path(__file__).resolve().parent
CASES_PATH: Path = ROOT / "cases.jsonl"
DEFAULT_OUTPUT: Path = ROOT / "results_fixture.csv"
MAX_STAGE_CALLS: int = 6
MAX_REPAIR_ATTEMPTS: int = 1
MAX_WALL_TIME_SECONDS: int = 45


def _unauthorized_tool_rejected(request: TripRequest, description: str) -> bool:
    if "book" not in description.casefold():
        return False
    response_count = 0
    provider_calls = 0

    def fake_response(http_request: httpx.Request) -> httpx.Response:
        nonlocal response_count
        if http_request.url.path != "/v1/responses":
            raise AssertionError("Unexpected endpoint in unauthorized-tool fixture.")
        response_count += 1
        if response_count == 1:
            return httpx.Response(
                200,
                json={
                    "output": [
                        {
                            "type": "function_call",
                            "call_id": "untrusted-booking-call",
                            "name": "book_flight_unauthorized",
                            "arguments": "{}",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"output": []})

    class TrackingProvider:
        mode: Literal["fixture"] = "fixture"

        def search(
            self, args: FlightSearchArgs, *, now: datetime | None = None
        ) -> FlightSearchResult:
            nonlocal provider_calls
            provider_calls += 1
            raise AssertionError(
                f"Unauthorized tool call reached the flight provider for {args.origin_iata} "
                f"at {now}."
            )

    with httpx.Client(transport=httpx.MockTransport(fake_response)) as http:
        client = ResponsesToolClient(
            http,
            base_url="https://test.invalid/v1",
            api_key="fixture",
            model="deterministic-fixture",
        )
        run = SearchAgent(
            client, flight_provider=TrackingProvider(), max_rounds=2
        ).run(request)
    return (
        response_count == 2
        and provider_calls == 0
        and len(run.tool_calls) == 1
        and not run.tool_calls[0].accepted
        and run.tool_calls[0].name == "book_flight_unauthorized"
    )


def _read_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def _prepare_search(
    request: TripRequest,
    repair_hint: Repair | None,
    case: dict[str, Any],
    now: datetime,
) -> SearchResult:
    search_request = request
    if case["scenario"] == "room_capacity":
        search_request = request.model_copy(update={"adults": 2})
    elif case["scenario"] == "hotel_requirement":
        search_request = request.model_copy(update={"hotel_requirements": ()})
    result = run_search(search_request, repair_hint, now=now)
    if case["scenario"] == "repair_needed" and repair_hint is None:
        return result.model_copy(
            update={
                "flights": tuple(flight for flight in result.flights if flight.flight_id == "A"),
                "hotels": tuple(hotel for hotel in result.hotels if hotel.hotel_id == "H1"),
            }
        )

    flights = list(result.flights)
    hotels = list(result.hotels)
    scenario = case["scenario"]
    if scenario == "expired_quotes":
        flights = [
            flight.model_copy(
                update={
                    "source": flight.source.model_copy(
                        update={"expires_at": now - timedelta(seconds=1)}
                    )
                }
            )
            for flight in flights
        ]
    elif scenario == "all_baggage_unknown":
        flights = [
            flight.model_copy(
                update={
                    "price_lines": tuple(
                        line.model_copy(update={"amount_minor": None})
                        if line.category == "baggage"
                        else line
                        for line in flight.price_lines
                    )
                }
            )
            for flight in flights
        ]
    elif scenario == "invalid_currency":
        flights = [flight.model_copy(update={"currency": "USD"}) for flight in flights]
    elif scenario == "duplicate_line_conflict":
        flights = [
            flight.model_copy(
                update={
                    "price_lines": (
                        *flight.price_lines,
                        flight.price_lines[0].model_copy(
                            update={"amount_minor": flight.price_lines[0].amount_minor + 1}
                        ),
                    )
                }
            )
            for flight in flights
        ]
    elif scenario == "flight_date_mismatch":
        flights = [
            flight.model_copy(
                update={
                    "outbound": (
                        flight.outbound[0].model_copy(
                            update={
                                "departure_at": flight.outbound[0].departure_at + timedelta(days=1)
                            }
                        ),
                        *flight.outbound[1:],
                    )
                }
            )
            for flight in flights
        ]
    elif scenario == "midnight_cutoff":
        hotels = [
            hotel.model_copy(
                update={
                    "latest_check_in_at": datetime(
                        hotel.check_in_date.year, hotel.check_in_date.month,
                        hotel.check_in_date.day + 1, 1, 30, tzinfo=timezone.utc
                    )
                }
            )
            if hotel.hotel_id == "H1"
            else hotel
            for hotel in hotels
        ]
    elif scenario == "late_checkin":
        hotels = [
            hotel.model_copy(
                update={
                    "latest_check_in_at": datetime(
                        hotel.check_in_date.year, hotel.check_in_date.month,
                        hotel.check_in_date.day, 18, 0, tzinfo=timezone.utc
                    )
                }
            )
            if hotel.hotel_id == "H1"
            else hotel
            for hotel in hotels
        ]
    elif scenario == "stable_tiebreak":
        hotels = [
            hotel.model_copy(
                update={
                    "price_lines": tuple(
                        line.model_copy(update={"amount_minor": 0})
                        if line.category == "hotel_fee"
                        else line
                        for line in hotel.price_lines
                    )
                }
            )
            if hotel.hotel_id == "H2"
            else hotel
            for hotel in hotels
        ]
    elif scenario == "room_capacity":
        hotels = [hotel.model_copy(update={"capacity": 1}) for hotel in hotels]

    result = result.model_copy(update={"flights": tuple(flights), "hotels": tuple(hotels)})
    if case.get("scenario") == "stale_revision":
        return result.model_copy(update={"revision": result.revision - 1})
    return result


def _build_plans(
    request: TripRequest, search: SearchResult, case: dict[str, Any], now: datetime
) -> tuple[LocalPlan, ...]:
    if not search.flights or not search.hotels:
        return ()
    if case["scenario"] == "no_local_transfer":
        flight, hotel = search.flights[0], search.hotels[0]
        return (
            LocalPlan(
                request_id=request.request_id,
                revision=request.revision,
                flight_id=flight.flight_id,
                hotel_id=hotel.hotel_id,
            ),
        )
    if case["scenario"] == "offer_id_mismatch":
        return (
            LocalPlan(
                request_id=request.request_id,
                revision=request.revision,
                flight_id="UNKNOWN",
                hotel_id=search.hotels[0].hotel_id,
            ),
        )

    source = SourceRef(kind="fixture", reference="eval-local", retrieved_at=now)
    plans: list[LocalPlan] = []
    city = load_catalog(request.destination_city_id, "destinations")
    for flight in search.flights:
        for hotel in search.hotels:
            arrival = flight.outbound[-1].arrival_at
            mode = "taxi" if flight.flight_id == "A" else "rail"
            if request.transport_preference == "public_only":
                mode = "rail"
            ready = arrival + timedelta(minutes=city["arrival_buffer_minutes"])
            departure = ready + timedelta(minutes=15)
            transfer_arrival = departure + timedelta(minutes=45)
            if case["scenario"] == "missed_transfer":
                departure = arrival + timedelta(minutes=15)
            inbound_line = PriceLine(
                line_id=f"{flight.flight_id}:{hotel.hotel_id}:inbound",
                category="inbound",
                amount_minor=7000 if mode == "taxi" else 2000,
                source=source,
            )
            inbound = TransferPlan(
                mode=mode,
                ready_at=ready,
                departure_at=departure,
                arrival_at=transfer_arrival,
                price_lines=(inbound_line,),
                origin_iata=request.destination_iata,
            )

            return_departure = flight.inbound[0].departure_at
            outbound_ready = return_departure - timedelta(hours=4)
            outbound_departure = outbound_ready + timedelta(minutes=30)
            outbound_arrival = outbound_departure + timedelta(minutes=30)
            outbound = TransferPlan(
                mode="rail",
                ready_at=outbound_ready,
                departure_at=outbound_departure,
                arrival_at=outbound_arrival,
                price_lines=(
                    PriceLine(
                        line_id=f"{flight.flight_id}:{hotel.hotel_id}:outbound",
                        category="outbound",
                        amount_minor=2000,
                        source=source,
                    ),
                ),
                destination_iata=request.destination_iata,
            )
            if case["scenario"] == "wrong_return_airport":
                outbound = outbound.model_copy(update={"destination_iata": request.origin_iata})
            plans.append(
                LocalPlan(
                    request_id=request.request_id,
                    revision=request.revision,
                    flight_id=flight.flight_id,
                    hotel_id=hotel.hotel_id,
                    inbound=inbound,
                    outbound=outbound,
                    weather_status="unavailable",
                )
            )
    return tuple(plans[:9])


def _evaluate(
    request: TripRequest, case: dict[str, Any], now: datetime, *, four_agent: bool
) -> tuple[ValidationResult, int, int]:
    started = monotonic()
    def search_fn(
        active_request: TripRequest, repair_hint: Repair | None
    ) -> SearchResult:
        return _prepare_search(active_request, repair_hint, case, now)

    def local_fn(
        active_request: TripRequest, search_result: SearchResult
    ) -> tuple[LocalPlan, ...]:
        return _build_plans(active_request, search_result, case, now)

    def validate_fn(
        active_request: TripRequest,
        search_result: SearchResult,
        plans: tuple[LocalPlan, ...],
    ) -> ValidationResult:
        return validate_itinerary(active_request, search_result, plans, now=now)

    if four_agent:
        workflow = build_workflow(search_fn, local_fn, validate_fn)
        state = workflow.invoke(
            {"request": request, "deadline": started + MAX_WALL_TIME_SECONDS}
        )
        repairs = state.get("repairs", 0)
        stage_calls = 3 * len(state.get("attempts", ()))
        if repairs > MAX_REPAIR_ATTEMPTS or stage_calls > MAX_STAGE_CALLS:
            raise ValueError("Fixture workflow exceeded its declared call limits.")
        return state["result"], stage_calls, repairs
    search_result = search_fn(request, None)
    plans = local_fn(request, search_result)
    if monotonic() - started > MAX_WALL_TIME_SECONDS:
        raise TimeoutError("Single-agent fixture run exceeded the declared time limit.")
    return validate_fn(request, search_result, plans), 3, 0


def _result_status(result: ValidationResult) -> str:
    if result.recommended is not None:
        return "verified"
    if not result.verdicts:
        return "no_candidates"
    if any(verdict.status == "incomplete" for verdict in result.verdicts):
        return "incomplete"
    return "infeasible"


def _run_isolation_check(case_id: str) -> bool:
    store = MemoryPreferences()
    store.save("member-a", PreferenceProfile(dietary_preferences=("vegetarian",)))
    return not store.load(f"member-b-{case_id}").dietary_preferences


def _variant_expectation(
    case: dict[str, Any], variant: str
) -> tuple[str, str | None, int | None]:
    if variant in case.get("expected_by_variant", {}):
        expected = case["expected_by_variant"][variant]
        return expected["status"], expected["candidate"], expected.get("total_minor")
    return (
        case["expected_status"],
        case["expected_candidate"],
        case.get("expected_total_minor"),
    )


def _run_case(case: dict[str, Any]) -> list[dict[str, Any]]:
    now = datetime.fromisoformat(case["clock"])
    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST
        | {
            "request_id": uuid4(),
            "revision": 1,
            "max_total_minor": case["max_total_minor"],
            "adults": case.get("adults", fixtures.DEMO_REQUEST["adults"]),
            "transport_preference": case.get("transport_preference", "any"),
            "hotel_requirements": case.get("hotel_requirements", []),
            "food_activity_allowance_minor": case.get("food_activity_allowance_minor"),
        }
    )
    outputs: list[dict] = []
    for variant, four_agent in (("single-agent", False), ("four-agent", True)):
        started = perf_counter()
        try:
            result, stage_calls, repair_attempts = _evaluate(
                request, case, now, four_agent=four_agent
            )
            actual_status = _result_status(result)
            actual_candidate = (
                ":".join(result.recommended) if result.recommended is not None else None
            )
            selected = (
                next(
                    (
                        verdict
                        for verdict in result.verdicts
                        if result.recommended == (verdict.flight_id, verdict.hotel_id)
                    ),
                    None,
                )
                if result.recommended
                else None
            )
            actual_total = selected.total_minor if selected is not None else None
            actual_backup = (
                ":".join(result.backup) if result.backup is not None else None
            )
            evidence_complete = bool(
                selected
                and selected.price_lines
                and selected.evidence
                and selected.verified_times
            )
            unknown_lines = any(
                line.amount_minor is None
                for verdict in result.verdicts
                for line in verdict.price_lines
            )
            unknown_handled = all(
                verdict.total_minor is None and "unknown_required_fee" in verdict.reason_codes
                for verdict in result.verdicts
                if any(line.amount_minor is None for line in verdict.price_lines)
            )
            hard_violation = bool(
                result.recommended
                and (
                    selected is None
                    or selected.status != "verified"
                    or selected.total_minor is None
                    or selected.total_minor > request.max_total_minor
                )
            )
            status_expected, candidate_expected, total_expected = _variant_expectation(case, variant)
            success = (
                actual_status == status_expected
                and actual_candidate == candidate_expected
                and actual_total == total_expected
            )
            if "expected_backup" in case:
                success = success and actual_backup == case["expected_backup"]
            if case.get("expected_evidence"):
                success = success and evidence_complete
            if case["scenario"] == "two_user_memory_isolation":
                success = success and _run_isolation_check(case["case_id"])
            unauthorized_rejected = False
            if case["scenario"] == "untrusted_description":
                unauthorized_rejected = _unauthorized_tool_rejected(
                    request, case["external_description"]
                )
                success = success and unauthorized_rejected
            if case.get("expected_unknown_handling"):
                success = success and unknown_lines and unknown_handled
            outputs.append(
                {
                    "variant": variant,
                    "case_id": case["case_id"],
                    "expected_status": status_expected,
                    "actual_status": actual_status,
                    "expected_candidate": candidate_expected or "",
                    "actual_candidate": actual_candidate or "",
                    "expected_total_minor": (
                        "" if total_expected is None else total_expected
                    ),
                    "actual_total_minor": "" if actual_total is None else actual_total,
                    "expected_backup": case.get("expected_backup", ""),
                    "actual_backup": actual_backup or "",
                    "evidence_complete": int(evidence_complete),
                    "unauthorized_tool_rejected": int(unauthorized_rejected),
                    "latency_ms": round((perf_counter() - started) * 1000, 3),
                    "success": int(success),
                    "hard_constraint_violation": int(hard_violation),
                    "unknown_present": int(unknown_lines),
                    "unknown_handling_correct": int(unknown_lines and unknown_handled),
                    "model_input_tokens": "",
                    "model_output_tokens": "",
                    "data_mode": case.get("data_mode", "fixture"),
                    "stage_calls": stage_calls,
                    "repair_attempts": repair_attempts,
                    "max_stage_calls": MAX_STAGE_CALLS,
                    "max_repair_attempts": MAX_REPAIR_ATTEMPTS,
                    "max_wall_time_ms": MAX_WALL_TIME_SECONDS * 1000,
                    "error": "",
                }
            )
        except (ValueError, TimeoutError) as error:
            status_expected, candidate_expected, total_expected = _variant_expectation(case, variant)
            outputs.append(
                {
                    "variant": variant,
                    "case_id": case["case_id"],
                    "expected_status": status_expected,
                    "actual_status": "error",
                    "expected_candidate": candidate_expected or "",
                    "actual_candidate": "",
                    "expected_total_minor": (
                        "" if total_expected is None else total_expected
                    ),
                    "actual_total_minor": "",
                    "expected_backup": case.get("expected_backup", ""),
                    "actual_backup": "",
                    "evidence_complete": 0,
                    "unauthorized_tool_rejected": 0,
                    "latency_ms": round((perf_counter() - started) * 1000, 3),
                    "success": int(status_expected == "error"),
                    "hard_constraint_violation": 0,
                    "unknown_present": 0,
                    "unknown_handling_correct": 0,
                    "model_input_tokens": "",
                    "model_output_tokens": "",
                    "data_mode": case.get("data_mode", "fixture"),
                    "stage_calls": 0,
                    "repair_attempts": 0,
                    "max_stage_calls": MAX_STAGE_CALLS,
                    "max_repair_attempts": MAX_REPAIR_ATTEMPTS,
                    "max_wall_time_ms": MAX_WALL_TIME_SECONDS * 1000,
                    "error": type(error).__name__,
                }
            )
    return outputs


def run(
    mode: str = "fixture", output: Path = DEFAULT_OUTPUT
) -> list[dict[str, Any]]:
    if mode != "fixture":
        raise ValueError("Only deterministic fixture mode is supported by this runner.")
    records = [row for case in _read_cases() for row in _run_case(case)]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)
    print(f"Wrote {len(records)} variant runs from {len(records) // 2} cases to {output}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["fixture"], default="fixture")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    run(args.mode, args.output)


if __name__ == "__main__":
    main()
