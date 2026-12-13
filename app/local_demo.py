"""Integrated fixture workflow. External models require an explicit CLI flag."""
from functools import partial
import os

import httpx
from dotenv import load_dotenv

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.local import local
from app.agents.search import run_search
from app.contracts import TripDraft
from app.local_validation import team_validator, validate_fixtures
from app.memory.preferences import MemoryPreferences
from app.memory.sessions import SessionStore
from app.model_client import ModelClient
from app.providers.fixture_flights import FixtureFlightProvider
from app.telemetry import observe
from app.workflow import build_workflow

DESTINATIONS = {"lisbon": {"LIS"}, "madrid": {"MAD"}}


def integrated_graph(client=None, validator=None, timeout=5.0):
    return build_workflow(
        partial(run_search, flight_provider=FixtureFlightProvider()),
        partial(local, client=client, model_timeout=timeout),
        validator or team_validator() or validate_fixtures,
    )


def demo(client=None, *, city="lisbon", validator=None, timeout=5.0):
    fields = fixtures.DEMO_REQUEST | {"dietary_preferences": ("vegetarian",)}
    if city == "madrid":
        fields.update(destination_city_id=city, destination_iata="MAD",
                      outbound_date="2027-04-14", return_date="2027-04-17")
    coordinator = Coordinator(SessionStore(), MemoryPreferences(), DESTINATIONS, fixtures.ORIGINS)
    with observe("trip.request"):
        with observe("agent.coordinator"):
            turn = coordinator.apply_turn("demo", "local", TripDraft.model_validate(fields))
            if turn.request is None:
                raise RuntimeError(turn.question)
        state = integrated_graph(client, validator, timeout).invoke({"request": turn.request})
        coordinator.sessions.record_result("demo", "local", state["result"])
        return state


def run(city="lisbon", live_model=False, require_team=False, ollama=False):
    validator = team_validator()
    if require_team and validator is None:
        raise SystemExit("Member 4 validator missing. No substitute allowed in this mode.")
    print("Travel data: fixture. Validator:", "team" if validator else "offline cross-check")
    if live_model or ollama:
        load_dotenv()
        if ollama:
            url, key, model = "http://localhost:11434/v1", "ollama", "llama3.1:8b"
        else:
            url, key, model = (os.getenv(k, "").strip() for k in
                               ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME"))
            if not all((url, key, model)):
                raise SystemExit("Course model unavailable: missing MODEL_BASE_URL, MODEL_API_KEY or MODEL_NAME.")
        with httpx.Client(trust_env=not ollama) as http:
            client = ModelClient(http, base_url=url, api_key=key, model=model,
                                 json_mode=os.getenv("MODEL_JSON_MODE", "1") != "0")
            state = demo(client, city=city, validator=validator, timeout=90.0)
    else:
        state = demo(city=city, validator=validator)
    print("Recommended:", state["result"].recommended, "Backup:", state["result"].backup)
    for v in state["result"].verdicts:
        print(v.flight_id, v.hotel_id, v.status, "EUR cents:", v.total_minor, v.reason_codes)
    for p in state["plans"]:
        print(p.flight_id, p.hotel_id, p.ranking_status, p.activities, p.dining_options)
    selected = next((p for p in state["plans"]
                     if (p.flight_id, p.hotel_id) == state["result"].recommended), None)
    if selected:
        print(selected.model_dump_json(indent=2))
    if live_model or ollama:
        attempted = {p.ranking_status for p in state["plans"]} - {"not_requested", "insufficient_evidence"}
        if attempted != {"ranked"}:
            raise SystemExit("Live ranking NOT verified. Check model access and output IDs.")
        print("Live ranking verified for all attempted calls.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", choices=DESTINATIONS, default="lisbon")
    parser.add_argument("--require-team", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live-model", action="store_true")
    group.add_argument("--ollama", action="store_true")
    run(**vars(parser.parse_args()))
