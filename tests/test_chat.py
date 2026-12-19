import json
from datetime import date
from time import monotonic
from uuid import uuid4

import httpx
import psycopg
import pytest

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.contracts import PreferenceProfile, TripDraft, TripRequest
from app.memory.preferences import MemoryPreferences
from app.memory.sessions import SessionStore, StaleSession
from app.model_client import ModelClient, ModelError
from app.service import TravelAssistant
from app.workflow import build_workflow


@pytest.fixture
def assistant():
    responses = []
    calls = []

    def provider(request):
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test"
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        context = json.loads(body["messages"][1]["content"])
        calls.append(context)
        decision = responses.pop(0)
        if isinstance(decision, httpx.Response):
            return decision
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(decision)}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 4},
        })

    coordinator = Coordinator(SessionStore(), MemoryPreferences(), fixtures.DESTINATIONS)
    flow = build_workflow(fixtures.search, fixtures.local, fixtures.validate).invoke
    with httpx.Client(transport=httpx.MockTransport(provider)) as http:
        client = ModelClient(http, base_url="https://test.invalid/v1", api_key="test", model="test")
        parser = ModelIntake(client, today=lambda: date(2027, 3, 1))
        yield TravelAssistant(coordinator, parser, flow), responses, calls


def test_model_chat_follow_up_and_profile_isolation(assistant):
    app, responses, calls = assistant
    responses.extend([
        {"patch": fixtures.DEMO_REQUEST | {"dietary_preferences": ["vegetarian"]}},
        {"patch": {"max_total_minor": 70000}},
        {"patch": {"dietary_preferences": ["vegetarian"]}},
        {"patch": fixtures.DEMO_REQUEST},
        {"patch": {}},
    ])
    first = app.handle_turn("alice", "one", "Two adults from London to Lisbon March 10–13.")
    assert first.itinerary.recommended == ("B", "H1")
    assert app.coordinator.preferences.load("alice") == PreferenceProfile()
    revised = app.handle_turn("alice", "one", "Make it 700 euros.")
    assert revised.itinerary.revision == first.itinerary.revision + 1
    assert revised.itinerary.request_id == first.itinerary.request_id
    assert calls[1]["recent_turns"][0]["assistant"] == (
        "A feasible itinerary has been verified; this is not a reservation."
    )
    assert calls[1]["draft"]["max_total_minor"] == 75000
    assert app.handle_turn("alice", "one", "/remember vegetarian meals").preference_saved
    assert calls[2]["mode"] == "remember"
    fresh = app.handle_turn("alice", "two", "Plan the same route.")
    assert fresh.itinerary.request_id != first.itinerary.request_id
    assert calls[3]["saved_preferences"]["dietary_preferences"] == ["vegetarian"]
    app.handle_turn("bob", "one", "Hello")
    assert calls[4]["saved_preferences"] == {}


def test_clarification_blocks_planning_even_on_complete_draft(assistant):
    app, responses, _ = assistant
    responses.extend([{"patch": fixtures.DEMO_REQUEST}, {"clarification": "Which Saturday?"}])
    app.handle_turn("alice", "one", "Plan the sample trip.")
    reply = app.handle_turn("alice", "one", "Make it Saturday.")
    assert reply.itinerary is None
    assert reply.message == "Which Saturday?"


def test_invalid_model_payload_cannot_change_trip(assistant):
    app, responses, _ = assistant
    responses.append({"patch": {"max_total_minor": "70000"}})
    with pytest.raises(ModelError, match="invalid intake"):
        app.handle_turn("alice", "one", "Make it 700 euros.")
    assert app.coordinator.sessions.get("alice", "one").revision == 0


def test_api_error_does_not_repeat_sensitive_provider_body(assistant):
    app, responses, _ = assistant
    responses.append(httpx.Response(401, text="example sensitive upstream text"))
    with pytest.raises(ModelError, match=r"^Model provider returned HTTP 401\.$"):
        app.handle_turn("alice", "one", "Plan the sample trip.")


def test_remember_rejects_non_preference_fields_and_handles_database_errors(assistant, monkeypatch):
    app, responses, _ = assistant
    responses.extend([
        {"patch": {"max_total_minor": 70000}},
        {"patch": {"dietary_preferences": ["vegetarian"]}},
    ])
    denied = app.handle_turn("alice", "one", "/remember my budget")
    assert not denied.preference_saved
    assert app.coordinator.preferences.load("alice") == PreferenceProfile()

    def fail_save(*args):
        raise psycopg.OperationalError("sensitive database diagnostics")

    monkeypatch.setattr(app.coordinator.preferences, "save", fail_save)
    failed = app.handle_turn("alice", "one", "/remember vegetarian meals")
    assert not failed.preference_saved
    assert "temporarily unavailable" in failed.message


def test_stale_intake_snapshot_is_rejected(assistant):
    app, _, _ = assistant
    coordinator = app.coordinator
    old = coordinator.sessions.get("alice", "one")
    coordinator.apply_turn("alice", "one", TripDraft(max_total_minor=75000))
    with pytest.raises(StaleSession):
        coordinator.apply_turn("alice", "one", TripDraft(max_total_minor=70000), expected=old)


def test_expired_deadline_stops_before_search():
    def unexpected_search(*args):
        pytest.fail("Search must not run after the deadline.")

    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 1}
    )
    flow = build_workflow(unexpected_search, fixtures.local, fixtures.validate)
    with pytest.raises(TimeoutError):
        flow.invoke({"request": request, "deadline": monotonic() - 1})


def test_explicit_total_budget_survives_missing_model_field(assistant):
    app, responses, calls = assistant
    responses.append({"patch": fixtures.DEMO_REQUEST | {"max_total_minor": None}})
    reply = app.handle_turn(
        "alice", "trip", "Plan the sample trip. Our budget is 750 EUR and we need carry-on."
    )
    assert reply.itinerary.recommended == ("B", "H1")
    assert calls[0]["stated_total_budget_minor"] == 75000

    revised = app.handle_turn("alice", "trip", "My total budget is 700 EUR for both travelers.")
    session = app.coordinator.sessions.get("alice", "trip")
    assert revised.itinerary.request_id == reply.itinerary.request_id
    assert session.draft.max_total_minor == 70000
    assert len(calls) == 1


@pytest.mark.parametrize("message", [
    "My budget is 750 EUR per person.",
    "My budget is 750 EUR or 900 EUR.",
    "Don't set the budget to 750 EUR.",
])
def test_ambiguous_budget_still_requires_model_interpretation(assistant, message):
    app, responses, calls = assistant
    responses.append({"clarification": "What is the total EUR budget?"})
    reply = app.handle_turn("alice", "trip", message)
    assert reply.itinerary is None
    assert calls[0]["stated_total_budget_minor"] is None
