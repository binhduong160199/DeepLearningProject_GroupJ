"""Offline LangGraph integration using fixture travel data and mocked HTTP."""
import json

import httpx
import pytest

from app.local_demo import demo
from app.model_client import ModelClient


def run_case(mode):
    calls = []

    def respond(request):
        prompt, context = json.loads(request.content)["messages"]
        assert "Local Logistics Agent" in prompt["content"]
        data = json.loads(context["content"])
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
