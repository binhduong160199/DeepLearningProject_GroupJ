"""Offline LangGraph integration using fixture travel data and mocked HTTP."""
import json

import httpx
import pytest

from app.local_demo import demo
from app.model_client import ModelClient, ModelError


def run_case(mode):
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        prompt, context = payload["messages"]
        data = json.loads(context["content"])
        if "arguments for search_flights" in prompt["content"]:
            schema = payload["response_format"]["json_schema"]
            assert schema["strict"] is True
            assert schema["schema"]["additionalProperties"] is False
            assert set(schema["schema"]["required"]) == set(data)
            if mode == "wrong_route":
                data["destination_iata"] = "MAD"
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(data)}}],
            })
        assert "Local Logistics Agent" in prompt["content"]
        calls.append(data)
        if mode == "timeout":
            raise httpx.ReadTimeout("mock timeout")
        answer = {
            "activity_id": "LIS-A05",
            "restaurant_id": "LIS-R02",
        }
        if mode == "invented":
            answer["restaurant_id"] = "fake"
        if mode == "extra":
            answer["price"] = 0
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 5},
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        state = demo(ModelClient(http, base_url="https://test.invalid/v1", api_key="mock", model="test"))
    assert len(calls) == 2
    assert len(state["plans"]) == 9
    return {(p.flight_id, p.hotel_id): p for p in state["plans"]}


def test_search_cannot_override_the_confirmed_route():
    with pytest.raises(ModelError, match="changed the validated flight search parameters"):
        run_case("wrong_route")


@pytest.mark.parametrize(
    ("city", "pair", "total_minor", "mode", "activity"),
    [
        ("paris", ("CDG-F1", "CDG-H1"), 66700, "rail", "CDG-A01"),
        ("rome", ("FCO-F1", "FCO-H1"), 66200, "rail", "FCO-A02"),
        ("barcelona", ("BCN-F1", "BCN-H1"), 61100, "airport_bus", "BCN-A02"),
        ("amsterdam", ("AMS-F1", "AMS-H1"), 67000, "rail", "AMS-A01"),
        ("berlin", ("BER-F1", "BER-H1"), 60200, "rail", "BER-A02"),
        ("vienna", ("VIE-F1", "VIE-H1"), 65100, "rail", "VIE-A01"),
        ("athens", ("ATH-F1", "ATH-H1"), 66000, "metro", "ATH-A02"),
    ],
)
def test_new_demo_city_has_verified_travel_data(city, pair, total_minor, mode, activity):
    state = demo(city=city)
    result = state["result"]
    assert result.recommended == pair
    assert result.backup is not None
    verdict = next(v for v in result.verdicts if (v.flight_id, v.hotel_id) == pair)
    assert verdict.total_minor == total_minor
    assert all(line.source.kind in {"fixture", "catalog"} for line in verdict.price_lines)
    plan = next(p for p in state["plans"] if (p.flight_id, p.hotel_id) == pair)
    assert plan.weather_status == "available"
    assert plan.inbound.mode == plan.outbound.mode == mode
    assert activity in plan.activities
    assert plan.dining_options


def test_ranked_graph():
    plans = run_case("ok")
    best = plans["B", "H1"]
    assert best.activities[0] == "LIS-A05"
    assert best.dining_options[0] == "LIS-R02"
    assert best.inbound.price_lines[0].amount_minor == 2000
    failed = plans["A", "H4"]
    assert "missed_check_in" in failed.reason_codes
    assert not failed.activities


@pytest.mark.parametrize("mode", ["timeout", "invented", "extra"])
def test_safe_fallback(mode):
    plan = run_case(mode)["B", "H1"]
    assert plan.activities[0] == "LIS-A01"
    assert plan.dining_options[0] == "LIS-R01"
