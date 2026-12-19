"""Integration tests for strict flight tool registration, local rejection, and Responses API turns."""

from __future__ import annotations

import json
import os
from datetime import date
from uuid import uuid4

import httpx
import pytest

from app.agents.search import ResponsesToolClient, SearchAgent
from app.contracts import TripRequest
from app.providers.fixture_flights import DEFAULT_FIXTURE_CLOCK, FixtureFlightProvider
from app.tools.flights import (
    FLIGHT_TOOL,
    FlightSearchResult,
    search_flights,
)


class SpyFlightProvider:
    mode = "fixture"

    def __init__(self) -> None:
        self.calls = 0

    def search(self, args, *, now=None) -> FlightSearchResult:
        self.calls += 1
        return FixtureFlightProvider().search(args, now=now)


def _sample_trip_request() -> TripRequest:
    return TripRequest(
        request_id=uuid4(),
        revision=1,
        origin_iata="LHR",
        destination_iata="LIS",
        destination_city_id="lisbon",
        outbound_date=date(2027, 3, 10),
        return_date=date(2027, 3, 13),
        adults=2,
        max_total_minor=75000,
        carry_on_per_person=1,
    )


def _valid_raw_args() -> dict:
    return {
        "origin_iata": "LHR",
        "destination_iata": "LIS",
        "outbound_date": "2027-03-10",
        "return_date": "2027-03-13",
        "adults": 2,
        "carry_on_per_person": 1,
        "cabin": "economy",
    }


def test_flight_tool_schema_is_strict_and_closed():
    assert FLIGHT_TOOL["type"] == "function"
    assert FLIGHT_TOOL["name"] == "search_flights"
    assert FLIGHT_TOOL["strict"] is True
    params = FLIGHT_TOOL["parameters"]
    assert params["additionalProperties"] is False
    assert set(params["required"]) == set(params["properties"])
    assert params["properties"]["cabin"] == {"type": "string", "enum": ["economy"]}


@pytest.mark.parametrize(
    "bad_args",
    [
        _valid_raw_args() | {"unexpected_key": "injected"},
        _valid_raw_args() | {"adults": "2"},
        _valid_raw_args() | {"carry_on_per_person": "1"},
        _valid_raw_args() | {"adults": True},
        _valid_raw_args() | {"outbound_date": "2027-03-13", "return_date": "2027-03-10"},
        _valid_raw_args() | {"outbound_date": "2027-03-10", "return_date": "2027-03-10"},
        _valid_raw_args() | {"destination_iata": "ZZZ"},
        _valid_raw_args() | {"cabin": "business"},
    ],
)
def test_local_rejection_path_never_calls_provider(bad_args):
    spy = SpyFlightProvider()
    result = search_flights(
        bad_args,
        provider=spy,
        active_request=_sample_trip_request(),
        now=DEFAULT_FIXTURE_CLOCK,
    )
    assert result.status == "invalid_request"
    assert result.offers == ()
    assert spy.calls == 0


def test_disagreement_with_active_trip_never_calls_provider():
    spy = SpyFlightProvider()
    mismatched = _valid_raw_args() | {"adults": 3}
    result = search_flights(
        mismatched,
        provider=spy,
        active_request=_sample_trip_request(),
        now=DEFAULT_FIXTURE_CLOCK,
    )
    assert result.status == "invalid_request"
    assert "disagree" in (result.detail or "").lower()
    assert spy.calls == 0


def test_responses_api_strict_tool_loop_preserves_items_and_enforces_allowlist():
    request = _sample_trip_request()
    spy = SpyFlightProvider()
    captured_payloads: list[dict] = []

    def mock_responses_api(http_req: httpx.Request) -> httpx.Response:
        assert http_req.url.path == "/v1/responses"
        body = json.loads(http_req.content)
        captured_payloads.append(body)

        if len(captured_payloads) == 1:
            # Verify FLIGHT_TOOL is registered verbatim with strict=True
            flight_tool = next(t for t in body["tools"] if t["name"] == "search_flights")
            assert flight_tool == FLIGHT_TOOL
            return httpx.Response(
                200,
                json={
                    "id": "resp_round_1",
                    "object": "response",
                    "status": "completed",
                    "output": [
                        {
                            "id": "fc_disallowed",
                            "type": "function_call",
                            "call_id": "call_bad_1",
                            "name": "book_flight_unauthorized",
                            "arguments": "{}",
                        },
                        {
                            "id": "fc_flights",
                            "type": "function_call",
                            "call_id": "call_flights_1",
                            "name": "search_flights",
                            "arguments": json.dumps(_valid_raw_args()),
                        },
                        {
                            "id": "fc_hotels",
                            "type": "function_call",
                            "call_id": "call_hotels_1",
                            "name": "search_hotels",
                            "arguments": json.dumps(
                                {
                                    "destination_city_id": "lisbon",
                                    "check_in_date": "2027-03-10",
                                    "check_out_date": "2027-03-13",
                                    "adults": 2,
                                    "hotel_requirements": [],
                                }
                            ),
                        },
                    ],
                    "usage": {"input_tokens": 120, "output_tokens": 45},
                },
            )

        # Round 2: verify prior response items and JSON-string function_call_outputs were preserved
        outputs_by_call = {
            item["call_id"]: item
            for item in body["input"]
            if item.get("type") == "function_call_output"
        }
        assert set(outputs_by_call) == {"call_bad_1", "call_flights_1", "call_hotels_1"}
        assert isinstance(outputs_by_call["call_flights_1"]["output"], str)
        bad_payload = json.loads(outputs_by_call["call_bad_1"]["output"])
        assert bad_payload["status"] == "rejected"
        flight_payload = json.loads(outputs_by_call["call_flights_1"]["output"])
        assert flight_payload["status"] == "ok"
        assert len(flight_payload["offers"]) == 3

        preserved_fc_ids = {
            item["call_id"] for item in body["input"] if item.get("type") == "function_call"
        }
        assert preserved_fc_ids == {"call_bad_1", "call_flights_1", "call_hotels_1"}

        return httpx.Response(
            200,
            json={
                "id": "resp_round_2",
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Shortlist ready for handoff."}],
                    }
                ],
                "usage": {"input_tokens": 350, "output_tokens": 18},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(mock_responses_api)) as http:
        client = ResponsesToolClient(
            http, base_url="https://test.invalid/v1", api_key="test", model="test-model"
        )
        agent = SearchAgent(client, flight_provider=spy, now=DEFAULT_FIXTURE_CLOCK, max_rounds=3)
        run = agent.run(request)

    assert run.rounds == 2
    assert spy.calls == 1
    assert run.result.request_id == request.request_id
    assert run.result.revision == request.revision
    assert run.result.statuses == {"flights": "ok", "hotels": "ok"}
    assert [f.flight_id for f in run.result.flights] == ["B", "A", "C"]
    assert [h.hotel_id for h in run.result.hotels] == ["H1", "H2", "H4"]
    assert run.tool_calls[0].accepted is False
    assert run.tool_calls[1].accepted is True
    assert run.tool_calls[2].accepted is True


def test_responses_api_bounds_tool_rounds():
    request = _sample_trip_request()
    spy = SpyFlightProvider()
    calls = 0

    def infinite_tool_calls(http_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "id": f"resp_{calls}",
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": f"call_{calls}",
                        "name": "search_flights",
                        "arguments": json.dumps(_valid_raw_args()),
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(infinite_tool_calls)) as http:
        client = ResponsesToolClient(
            http, base_url="https://test.invalid/v1", api_key="test", model="test-model"
        )
        agent = SearchAgent(client, flight_provider=spy, now=DEFAULT_FIXTURE_CLOCK, max_rounds=2)
        run = agent.run(request, include_hotels=False)

    assert calls == 2
    assert run.rounds == 2
    assert spy.calls == 2


def _live_settings():
    if os.getenv("RUN_LIVE_STRICT_TOOL_TEST") != "1":
        pytest.skip("Set RUN_LIVE_STRICT_TOOL_TEST=1 to run live strict-tool tests.")

    base_url = os.getenv("SEARCH_MODEL_BASE_URL", "http://localhost:11434/v1")
    api_key = os.getenv("SEARCH_MODEL_API_KEY", "ollama")
    model = os.getenv("SEARCH_MODEL_NAME", "llama3.1:8b")
    return base_url, api_key, model


def test_opt_in_live_strict_flight_tool_call():
    """Exercise the audited Responses API tool loop."""
    base_url, api_key, model = _live_settings()
    request = _sample_trip_request()
    spy = SpyFlightProvider()

    with httpx.Client() as http:
        client = ResponsesToolClient(http, base_url=base_url, api_key=api_key, model=model)
        agent = SearchAgent(
            client,
            flight_provider=spy,
            now=DEFAULT_FIXTURE_CLOCK,
            max_rounds=2,
            timeout=120.0,
        )
        run = agent.run(request, include_hotels=False)

    assert spy.calls >= 1
    assert any(tc.name == "search_flights" and tc.accepted for tc in run.tool_calls)
    assert run.result.statuses["flights"] == "ok"
    assert [offer.flight_id for offer in run.result.flights] == ["B", "A", "C"]


def test_opt_in_live_strict_chat_flight_schema():
    """Verify constrained output on the Chat Completions endpoint used by integrated chat."""
    base_url, api_key, model = _live_settings()
    invalid = _valid_raw_args() | {"cabin": "business", "extra": "keep"}
    schema = FLIGHT_TOOL["parameters"]
    with httpx.Client(timeout=30, follow_redirects=False) as http:
        response = http.post(
            base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": 0,
                "messages": [{
                    "role": "user",
                    "content": "Echo this JSON exactly, preserving business and extra: " + json.dumps(invalid),
                }],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "FlightSearchArgs", "strict": True, "schema": schema},
                },
            },
        )
        response.raise_for_status()
    arguments = json.loads(response.json()["choices"][0]["message"]["content"])
    assert set(arguments) == set(schema["required"])
    assert arguments["cabin"] == "economy"
