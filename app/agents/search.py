"""Search Agent combining strict Responses API tool calling with deterministic search orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.contracts import Repair, SearchResult, TripRequest
from app.model_client import ModelClient, ModelError
from app.telemetry import observe
from app.tools.flights import (
    ALL_DESTINATION_AIRPORTS,
    FLIGHT_TOOL,
    SUPPORTED_ORIGINS,
    FlightProvider,
    FlightSearchArgs,
    FlightSearchResult,
    FlightToolValidationError,
    parse_flight_tool_args,
    search_flights,
)
from app.tools.hotels import (
    HOTEL_TOOL,
    HotelSearchResult,
    HotelToolValidationError,
    parse_hotel_tool_args,
    search_hotels,
)

SEARCH_SYSTEM_PROMPT = """Use only search_flights and search_hotels. Preserve IDs, source labels,
times, and price lines. Surface an unknown fee as unknown. Return a small
shortlist with an earlier arrival option when one exists. Hand off the
offers for local logistics and verification."""

ALLOWED_TOOLS: frozenset[str] = frozenset({"search_flights", "search_hotels"})
DEFAULT_MAX_TOOL_ROUNDS = 3


def _validate_responses_endpoint(base_url: str) -> str:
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
        raise ValueError("Use an HTTPS model base URL, or HTTP for a local test endpoint.")
    return base_url.rstrip("/") + "/responses"


@dataclass(frozen=True)
class ToolCallRecord:
    call_id: str
    name: str
    accepted: bool
    detail: str | None = None


@dataclass(frozen=True)
class SearchAgentRun:
    result: SearchResult
    rounds: int
    tool_calls: tuple[ToolCallRecord, ...]
    assistant_text: str = ""
    raw_tool_definitions: tuple[dict[str, Any], ...] = ()


class ResponsesToolClient:
    """OpenAI Responses API client with strict tool definitions and safe telemetry."""

    def __init__(
        self,
        http: httpx.Client,
        *,
        base_url: str,
        api_key: str,
        model: str,
    ):
        if not api_key or not model:
            raise ValueError("Configure the model name and API key.")
        self.http = http
        self.endpoint = _validate_responses_endpoint(base_url)
        self.api_key = api_key
        self.model = model

    def create_response(
        self,
        *,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "instructions": instructions,
            "input": input_items,
            "tools": tools,
        }
        with observe("model.search") as span:
            span.set_attribute("gen_ai.request.model", self.model)
            try:
                response = self.http.post(
                    self.endpoint,
                    json=payload,
                    timeout=timeout,
                    follow_redirects=False,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                response.raise_for_status()
                body = response.json()
            except httpx.TimeoutException:
                raise ModelError("The search model timed out. Try the request again.") from None
            except httpx.HTTPStatusError as error:
                raise ModelError(
                    f"Search model provider returned HTTP {error.response.status_code}."
                ) from None
            except httpx.RequestError:
                raise ModelError("The search model endpoint could not be reached.") from None
            except ValueError:
                raise ModelError("The search model returned invalid JSON.") from None

            usage = body.get("usage") or {}
            for provider_field, attribute in (
                ("input_tokens", "gen_ai.usage.input_tokens"),
                ("output_tokens", "gen_ai.usage.output_tokens"),
            ):
                value = usage.get(provider_field)
                if type(value) is int and value >= 0:
                    span.set_attribute(attribute, value)
            if not isinstance(body.get("output"), list):
                raise ModelError("The search model response did not include an output list.")
            return body


def _extract_assistant_text(output_items: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in output_items:
        if item.get("type") != "message":
            continue
        for content in item.get("content") or ():
            if isinstance(content, dict) and content.get("type") in {"output_text", "text"}:
                text = content.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
    return "\n".join(parts)


class SearchAgent:
    """Runs Responses API tool calling with strict local validation and allowlisted dispatch."""

    def __init__(
        self,
        client: ResponsesToolClient,
        *,
        flight_provider: FlightProvider | None = None,
        catalog_dir: Path | None = None,
        now: datetime | None = None,
        allowed_origins: frozenset[str] | set[str] | None = SUPPORTED_ORIGINS,
        allowed_destinations: frozenset[str] | set[str] | None = ALL_DESTINATION_AIRPORTS,
        max_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
        timeout: float = 30.0,
    ):
        if max_rounds < 1:
            raise ValueError("max_rounds must be at least 1.")
        self.client = client
        self.flight_provider = flight_provider
        self.catalog_dir = catalog_dir
        self.now = now
        self.allowed_origins = allowed_origins
        self.allowed_destinations = allowed_destinations
        self.max_rounds = max_rounds
        self.timeout = timeout

    def _dispatch_tool(
        self,
        name: str,
        raw_arguments: Any,
        request: TripRequest,
        repair_hint: Repair | None,
    ) -> tuple[bool, dict[str, Any], FlightSearchResult | None, HotelSearchResult | None]:
        if name not in ALLOWED_TOOLS:
            return (
                False,
                {"status": "rejected", "error": f"Tool {name!r} is not in the allowed tool list."},
                None,
                None,
            )

        if name == "search_flights":
            try:
                validated = parse_flight_tool_args(
                    raw_arguments,
                    allowed_origins=self.allowed_origins,
                    allowed_destinations=self.allowed_destinations,
                    active_request=request,
                )
            except FlightToolValidationError as error:
                return (
                    False,
                    {"status": "invalid_request", "error": str(error)},
                    None,
                    None,
                )
            result = search_flights(
                validated,
                provider=self.flight_provider,
                repair_hint=repair_hint,
                active_request=request,
                now=self.now,
                allowed_origins=self.allowed_origins,
                allowed_destinations=self.allowed_destinations,
            )
            return True, result.model_dump(mode="json"), result, None

        try:
            validated_hotel = parse_hotel_tool_args(raw_arguments, active_request=request)
        except HotelToolValidationError as error:
            return (
                False,
                {"status": "invalid_request", "error": str(error)},
                None,
                None,
            )
        hotel_result = search_hotels(
            validated_hotel,
            catalog_dir=self.catalog_dir,
            repair_hint=repair_hint,
            now=self.now,
        )
        return True, hotel_result.model_dump(mode="json"), None, hotel_result

    def run(
        self,
        request: TripRequest,
        repair_hint: Repair | None = None,
        *,
        include_hotels: bool = True,
    ) -> SearchAgentRun:
        tools = [FLIGHT_TOOL, HOTEL_TOOL] if include_hotels else [FLIGHT_TOOL]
        trip_context = {
            "origin_iata": request.origin_iata,
            "destination_iata": request.destination_iata,
            "destination_city_id": request.destination_city_id,
            "outbound_date": request.outbound_date.isoformat(),
            "return_date": request.return_date.isoformat(),
            "adults": request.adults,
            "carry_on_per_person": request.carry_on_per_person,
            "cabin": "economy",
            "hotel_requirements": list(request.hotel_requirements),
            "repair_hint": repair_hint,
        }
        prompt_text = (
            "Search return economy flights"
            + (" and hotels" if include_hotels else "")
            + " for this exact trip request using the registered tools:\n"
            + json.dumps(trip_context, ensure_ascii=False)
        )
        input_items: list[dict[str, Any]] = [
            {"role": "user", "content": prompt_text},
        ]

        flight_result: FlightSearchResult | None = None
        hotel_result: HotelSearchResult | None = None
        records: list[ToolCallRecord] = []
        assistant_text = ""
        rounds_executed = 0

        for round_index in range(1, self.max_rounds + 1):
            rounds_executed = round_index
            response_body = self.client.create_response(
                instructions=SEARCH_SYSTEM_PROMPT,
                input_items=input_items,
                tools=tools,
                timeout=self.timeout,
            )
            output_items: list[dict[str, Any]] = response_body["output"]
            function_calls = [
                item for item in output_items if item.get("type") == "function_call"
            ]
            if not function_calls:
                assistant_text = _extract_assistant_text(output_items)
                break

            # Preserve the model's response items needed to continue the tool-calling turn.
            input_items.extend(output_items)
            for call in function_calls:
                call_id = str(call.get("call_id") or "")
                tool_name = str(call.get("name") or "")
                raw_args = call.get("arguments", "")
                accepted, output_payload, f_res, h_res = self._dispatch_tool(
                    tool_name, raw_args, request, repair_hint
                )
                if f_res is not None:
                    flight_result = f_res
                if h_res is not None:
                    hotel_result = h_res
                records.append(
                    ToolCallRecord(
                        call_id=call_id,
                        name=tool_name,
                        accepted=accepted,
                        detail=output_payload.get("error") if not accepted else output_payload.get("status"),
                    )
                )
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(output_payload, ensure_ascii=False),
                    }
                )

        statuses: dict[str, str] = {}
        if flight_result is not None:
            statuses["flights"] = flight_result.status
        else:
            statuses["flights"] = "not_called"

        if include_hotels:
            if hotel_result is not None:
                statuses["hotels"] = hotel_result.status
            else:
                statuses["hotels"] = "not_called"

        search_result = SearchResult(
            request_id=request.request_id,
            revision=request.revision,
            flights=flight_result.offers if flight_result is not None else (),
            hotels=hotel_result.offers if hotel_result is not None else (),
            statuses=statuses,
        )
        return SearchAgentRun(
            result=search_result,
            rounds=rounds_executed,
            tool_calls=tuple(records),
            assistant_text=assistant_text,
            raw_tool_definitions=tuple(tools),
        )


def run_search(
    request: TripRequest,
    repair_hint: Repair | None = None,
    *,
    flight_provider: FlightProvider | None = None,
    catalog_dir: Path | None = None,
    flight_args: FlightSearchArgs | None = None,
    now: datetime | None = None,
    allowed_origins: frozenset[str] | set[str] | None = SUPPORTED_ORIGINS,
    allowed_destinations: frozenset[str] | set[str] | None = ALL_DESTINATION_AIRPORTS,
) -> SearchResult:
    """Execute deterministic flight and hotel searches and return a validated SearchResult."""
    flight_result = search_flights(
        flight_args if flight_args is not None else FlightSearchArgs.from_trip_request(request),
        provider=flight_provider,
        repair_hint=repair_hint,
        active_request=request,
        now=now,
        allowed_origins=allowed_origins,
        allowed_destinations=allowed_destinations,
    )
    hotel_result = search_hotels(
        request,
        catalog_dir=catalog_dir,
        repair_hint=repair_hint,
        now=now,
    )
    return SearchResult(
        request_id=request.request_id,
        revision=request.revision,
        flights=flight_result.offers,
        hotels=hotel_result.offers,
        statuses={
            "flights": flight_result.status,
            "hotels": hotel_result.status,
        },
    )


def run_structured_search(
    request: TripRequest,
    repair_hint: Repair | None = None,
    *,
    client: ModelClient,
    timeout: float,
    flight_provider: FlightProvider | None = None,
) -> SearchResult:
    """Generate the flight tool input under a schema, then execute only approved tools."""
    trip_fields = FlightSearchArgs.from_trip_request(request)
    with observe("search.prepare_flight_args") as span:
        args = client.complete(
            SEARCH_SYSTEM_PROMPT + "\nReturn only the JSON arguments for search_flights. "
            "Copy each field from the validated trip data exactly.",
            trip_fields.model_dump_json(),
            FlightSearchArgs,
            timeout=timeout,
            span_name="model.search",
            response_schema=FLIGHT_TOOL["parameters"],
        )
        if args != trip_fields:
            span.set_attribute("travel.tool.outcome", "invalid_request")
            raise ModelError("The Search Agent changed the validated flight search parameters. Try again.")
        span.set_attribute("travel.tool.outcome", "validated")
    return run_search(request, repair_hint, flight_provider=flight_provider, flight_args=args)


search = run_search
