"""Member 3 contract, offline acceptance and deadline tests."""
from datetime import datetime
import json

import pytest

from app import local_demo
from app.agents.local import local
from app.local_validation import validate_fixtures
from app.tools import transfers


@pytest.mark.parametrize("city, pair, expected", [
    ("lisbon", ("B", "H1"), 68000), ("madrid", ("MB", "M1"), 67200),
])
def test_all_pairs(city, pair, expected):
    state = local_demo.demo(city=city, validator=validate_fixtures)
    result = state["result"]
    assert len(result.verdicts) == len(state["plans"]) == 9
    assert result.recommended == pair and result.backup != pair
    assert result.verdicts[0].total_minor == expected
    assert state["plans"][0].estimated_extras_minor > 0
    assert state["plans"][0].local_evidence["activity_hours"]


def test_priced_alternatives_and_unknowns():
    state = local_demo.demo(validator=validate_fixtures)
    plans = {(p.flight_id, p.hotel_id): p for p in state["plans"]}
    verdicts = {(p.flight_id, p.hotel_id): p for p in state["result"].verdicts}
    leg = plans["B", "H1"].inbound
    assert (leg.from_area, leg.to_area) == ("LIS", "center")
    assert leg.alternative.price_lines[0].amount_minor == 7000
    assert plans["A", "H1"].inbound.fallback_reason == "missed_transfer"
    assert verdicts["A", "H1"].total_minor == 77000
    assert verdicts["A", "H1"].status == "infeasible"
    assert verdicts["C", "H1"].total_minor is None
    assert "unknown_required_fee" in verdicts["C", "H1"].reason_codes
    assert state["result"].backup == ("B", "H2")


def test_team_handoff():
    calls = []
    def accept(req, search, plans):
        assert len(plans) == 9
        calls.append(req.revision)
        return validate_fixtures(req, search, plans)
    state = local_demo.demo(validator=accept)
    assert calls == [state["request"].revision]


def test_no_silent_validator_substitution(monkeypatch):
    monkeypatch.setattr(local_demo, "team_validator", lambda: None)
    with pytest.raises(SystemExit, match="missing"):
        local_demo.run(require_team=True)


def test_wrong_revision_and_limit():
    state = local_demo.demo(validator=validate_fixtures)
    req, offers = state["request"], state["search"]
    for change in ({"revision": req.revision + 1}, {"flights": offers.flights * 2}):
        with pytest.raises(ValueError):
            local(req, offers.model_copy(update=change))


@pytest.fixture
def fictional(tmp_path, monkeypatch):
    source = transfers.DATA_DIR
    for category in ("destinations", "transfers"):
        obj = json.loads((source / category / "lisbon.json").read_text())
        obj["destination_city_id"] = "testville"
        if category == "destinations":
            obj.update(city_name="Testville", hotel_areas=["port"], airport_codes=["TST"])
        else:
            obj.update(airport_code="TST", hotel_walk_minutes={"port": 5})
            obj["inbound"].update(service_dates=["2027-03-10"], departures=["24:20"])
        (tmp_path / category).mkdir()
        (tmp_path / category / "testville.json").write_text(json.dumps(obj))
    monkeypatch.setattr(transfers, "DATA_DIR", tmp_path)
    transfers.load_catalog.cache_clear()
    yield transfers.load_catalog("testville", "transfers")["inbound"]
    transfers.load_catalog.cache_clear()


def overnight():
    return transfers.find_airport_transfer(
        "testville", "port", datetime.fromisoformat("2027-03-10T23:25:00+00:00"),
        2, "inbound", "public_only", datetime.fromisoformat("2027-03-11T01:00:00+00:00"))


def test_extended_hours(fictional):
    plan, error = overnight()
    assert error is None and plan.alternative is None
    assert plan.arrival_at.isoformat() == "2027-03-11T00:55:00+00:00"


def test_next_service_day(fictional):
    fictional.update(service_dates=["2027-03-11"], departures=["00:20"])
    assert overnight()[0].departure_at.day == 11


def test_stale_schedule(fictional):
    fictional["valid_until"] = "2027-03-09"
    assert overnight() == (None, "stale_schedule")


def test_live_failure_is_reported(monkeypatch):
    from app.model_client import ModelError
    monkeypatch.setattr(local_demo.ModelClient, "complete",
                        lambda *a, **k: (_ for _ in ()).throw(ModelError("offline")))
    with pytest.raises(SystemExit, match="NOT verified"):
        local_demo.run(ollama=True)


def test_madrid_airport_bus_with_production_validator():
    from app.tools.validate_itinerary import validate_itinerary

    state = local_demo.demo(city="madrid", validator=validate_itinerary)
    result = state["result"]

    assert result.recommended == ("MB", "M1")

    selected = next(
        v for v in result.verdicts
        if (v.flight_id, v.hotel_id) == result.recommended
    )

    assert selected.status == "verified"
    assert selected.total_minor == 67200
    assert "unsupported_transport" not in selected.reason_codes
