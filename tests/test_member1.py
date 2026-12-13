from uuid import uuid4

import pytest
from pydantic import ValidationError

from app import fixtures
from app.agents.coordinator import Coordinator
from app.contracts import PreferenceProfile, TripDraft, TripRequest, ValidationResult
from app.memory.preferences import MemoryPreferences
from app.memory.sessions import SessionStore
from app.workflow import build_workflow


@pytest.fixture
def coordinator():
    return Coordinator(SessionStore(), MemoryPreferences(), fixtures.DESTINATIONS)


def test_partial_request_and_invalid_dates(coordinator):
    result = coordinator.apply_turn("one", "trip", TripDraft(origin_iata="LHR"))
    assert result.request is None
    assert result.question == "Which airport are you flying to?"
    with pytest.raises(ValidationError):
        TripDraft.model_validate(fixtures.DEMO_REQUEST | {"return_date": "2027-03-08"})


def test_preferences_session_and_user_isolation(coordinator):
    coordinator.preferences.save("one", PreferenceProfile(dietary_preferences=("vegetarian",)))
    first = coordinator.apply_turn("one", "trip", TripDraft.model_validate(fixtures.DEMO_REQUEST))
    revised = coordinator.apply_turn("one", "trip", TripDraft(max_total_minor=70000))
    assert revised.request.revision == first.request.revision + 1
    assert revised.request.max_total_minor == 70000
    assert revised.request.outbound_date == first.request.outbound_date
    assert revised.request.dietary_preferences == ("vegetarian",)
    fresh = coordinator.apply_turn("one", "fresh", TripDraft())
    other = coordinator.apply_turn("two", "trip", TripDraft())
    assert fresh.session.draft.dietary_preferences == ("vegetarian",)
    assert fresh.session.draft.max_total_minor is None
    assert other.session.draft.dietary_preferences is None


def test_bounded_context_and_stale_result(coordinator):
    first = coordinator.apply_turn("one", "trip", TripDraft.model_validate(fixtures.DEMO_REQUEST))
    for index in range(8):
        updated = coordinator.apply_turn("one", "trip", TripDraft(max_total_minor=70000 + index),
                                         f"turn {index}")
    assert updated.session.recent_turns == tuple(f"turn {i}" for i in range(2, 8))
    old = ValidationResult(request_id=first.request.request_id, revision=first.request.revision)
    assert not coordinator.sessions.record_result("one", "trip", old)


@pytest.mark.parametrize(("budget", "recommended"), [(75000, ("B", "H1")), (67000, None)])
def test_workflow_attempts_one_repair(budget, recommended):
    attempts = []

    def search(request, repair):
        attempts.append(repair)
        return fixtures.search(request, repair)

    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 1, "max_total_minor": budget}
    )
    state = build_workflow(search, fixtures.local, fixtures.validate).invoke({"request": request})
    assert attempts == [None, "earlier_arrival"]
    assert state["repairs"] == 1
    assert state["attempts"][0].verdicts[0].total_minor == 77000
    assert state["attempts"][0].verdicts[0].reason_codes == ("over_budget",)
    assert state["result"].recommended == recommended
    assert state["result"].verdicts[0].total_minor == 68000


def test_workflow_rejects_mismatched_revisions():
    def stale_search(request, repair):
        return fixtures.search(request, repair).model_copy(update={"revision": 0})

    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 1}
    )
    workflow = build_workflow(stale_search, fixtures.local, fixtures.validate)
    with pytest.raises(ValueError, match="different trip revision"):
        workflow.invoke({"request": request})
