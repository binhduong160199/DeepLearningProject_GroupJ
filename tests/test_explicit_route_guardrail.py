from unittest.mock import Mock

import pytest

from app import fixtures
from app.agents.intake import IntakeDecision, ModelIntake
from app.contracts import PreferenceProfile, TripDraft
from app.local_demo import DEMO_TRIPS, DESTINATIONS
from app.memory.sessions import Session


@pytest.mark.parametrize("city", [
    "rome",
    "barcelona",
    "amsterdam",
    "athens",
])
def test_explicit_route_restores_missing_model_fields(city):
    scenario = DEMO_TRIPS[city]

    message = (
        f"Plan a trip for two adults from LHR to {scenario['city']} "
        f"from {scenario['outbound']} to {scenario['returning']}. "
        "Our budget is 750 EUR and each person needs one carry-on."
    )

    client = Mock()
    client.complete.return_value = IntakeDecision(
        patch=TripDraft(
            origin_iata=None,
            destination_city_id=None,
            destination_iata=None,
            adults=2,
        )
    )

    result = ModelIntake(client).interpret(
        message,
        Session(),
        PreferenceProfile(),
        DESTINATIONS,
        origins=fixtures.ORIGINS,
        remember=False,
        timeout=90,
    )

    assert result.patch.origin_iata == "LHR"
    assert result.patch.destination_city_id == city
    assert result.patch.destination_iata in DESTINATIONS[city]
    assert result.patch.max_total_minor == 75000
    assert result.clarification is None


@pytest.mark.parametrize("model_value", [None, 0])
def test_explicit_carry_on_overrides_model_omission(model_value):
    scenario = DEMO_TRIPS["lisbon"]
    message = (
        f"Plan a trip for two adults from LHR to {scenario['city']} "
        f"from {scenario['outbound']} to {scenario['returning']}. "
        "Our budget is 750 EUR and each person needs one carry-on."
    )

    client = Mock()
    client.complete.return_value = IntakeDecision(
        patch=TripDraft(
            adults=2,
            carry_on_per_person=model_value,
        )
    )

    decision = ModelIntake(client).interpret(
        message,
        Session(),
        PreferenceProfile(),
        DESTINATIONS,
        origins=fixtures.ORIGINS,
        remember=False,
        timeout=90,
    )

    assert decision.patch.carry_on_per_person == 1
    assert decision.patch.origin_iata == "LHR"
    assert decision.patch.destination_city_id == "lisbon"
    assert decision.patch.max_total_minor == 75000


@pytest.mark.parametrize(
    ("clarification", "expected"),
    [
        ("Which airport are you departing from?", None),
        ("Which airport are you flying to?", None),
        ("Which city are you visiting?", None),
        ("Which Saturday?", "Which Saturday?"),
    ],
)
def test_route_clarification_only_cleared_when_resolved(
    clarification, expected
):
    scenario = DEMO_TRIPS["rome"]
    message = (
        f"Plan a trip for two adults from LHR to {scenario['city']} "
        f"from {scenario['outbound']} to {scenario['returning']}. "
        "Our budget is 750 EUR and each person needs one carry-on."
    )

    client = Mock()
    client.complete.return_value = IntakeDecision(
        patch=TripDraft(adults=2),
        clarification=clarification,
    )

    decision = ModelIntake(client).interpret(
        message,
        Session(),
        PreferenceProfile(),
        DESTINATIONS,
        origins=fixtures.ORIGINS,
        remember=False,
        timeout=90,
    )

    assert decision.patch.origin_iata == "LHR"
    assert decision.patch.destination_city_id == "rome"
    assert decision.patch.destination_iata == "FCO"
    assert decision.clarification == expected
