"""Run a repeatable fixture demo or open a model-backed terminal chat."""

import argparse
import json
import os
from uuid import uuid4

import httpx
import psycopg
from dotenv import load_dotenv
from pydantic import ValidationError

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.agents.search import run_search
from app.contracts import PreferenceProfile, TripDraft, TripRequest
from app.memory.preferences import MemoryPreferences, PostgresPreferences
from app.memory.sessions import SessionStore, StaleSession
from app.model_client import ModelClient, ModelError
from app.observability import configure_tracing
from app.providers.duffel import DuffelFlightProvider
from app.providers.fixture_flights import FixtureFlightProvider
from app.service import TravelAssistant, Workflow
from app.telemetry import observe
from app.tools.flights import FLIGHT_TOOL, offer_cost_summary
from app.workflow import build_workflow


def run_chat(assistant: TravelAssistant, user_id: str):
    session = 1
    print("Travel chat uses fixture offers. Commands: /new, /remember <preference>, /quit.")
    while True:
        try:
            message = input("You> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if message == "/quit":
            return
        if message == "/new":
            session += 1
            print(f"Started session {session}.")
            continue
        if not message:
            continue
        try:
            reply = assistant.handle_turn(user_id, str(session), message)
        except (ModelError, StaleSession, TimeoutError) as error:
            print(f"Coordinator> {error}")
            continue
        print(f"Coordinator> {reply.message}")
        if reply.itinerary is not None:
            print(reply.itinerary.model_dump_json(indent=2))
        if reply.local_plan is not None and reply.local_plan.local_evidence:
            print("Local plan for the recommended offer (optional extras are separate):")
            print(reply.local_plan.model_dump_json(
                indent=2, include={
                    "local_evidence", "estimated_extras_minor", "budget_allowance_minor",
                    "weather_status", "ranking_status",
                },
            ))


def run_demo(coordinator: Coordinator, flow: Workflow, user_id: str):
    def plan(session_id, fields):
        patch = TripDraft.model_validate(fields)
        with observe("trip.request"):
            with observe("agent.coordinator"):
                turn = coordinator.apply_turn(user_id, session_id, patch, "Structured trip update")
            if turn.request is None:
                raise RuntimeError(turn.question)
            state = flow({"request": turn.request})
            result = state["result"]
            if not coordinator.sessions.record_result(user_id, session_id, result):
                raise RuntimeError("The trip changed while the workflow was running.")

        print(f"Session {session_id}, revision {turn.request.revision}, "
              f"repairs {state.get('repairs', 0)}, diet {turn.request.dietary_preferences}")
        for attempt in state["attempts"][:-1]:
            for verdict in attempt.verdicts:
                print(f"  Rejected {verdict.flight_id}: {verdict.total_minor} cents "
                      f"({', '.join(verdict.reason_codes)})")
        print(result.model_dump_json(indent=2))

    print("Offline planning demo (fixture prices).")
    print(f"Saved profile before demo: {coordinator.preferences.load(user_id).model_dump_json()}")
    plan("first", fixtures.DEMO_REQUEST)
    plan("first", {"max_total_minor": 70000})
    # The scripted demo explicitly opts into saving a single preference.
    coordinator.preferences.save(user_id, PreferenceProfile(dietary_preferences=("vegetarian",)))
    plan("fresh", fixtures.DEMO_REQUEST)


def run_search_demo(provider_mode: str):
    """Demonstrate Member 2 strict flight tool schema, €300+€80 vs €340 comparison, and hotel catalog."""
    request = TripRequest.model_validate(
        fixtures.DEMO_REQUEST | {"request_id": uuid4(), "revision": 1}
    )
    provider = DuffelFlightProvider() if provider_mode == "duffel" else FixtureFlightProvider()
    result = run_search(request, flight_provider=provider)
    print(f"Member 2 Search Demo ({provider_mode} flights + catalog hotels)")
    print("Strict flight tool definition:")
    print(json.dumps(FLIGHT_TOOL, indent=2))
    print(f"\nStatuses: {result.statuses}")
    print("\nShortlisted flights:")
    for offer in result.flights:
        complete, subtotal = offer_cost_summary(offer.price_lines)
        lines = ", ".join(
            f"{line.category}={'unknown' if line.amount_minor is None else f'€{line.amount_minor / 100:.2f}'}"
            for line in offer.price_lines
        )
        total_label = f"€{subtotal / 100:.2f}" if complete else f"incomplete (known €{subtotal / 100:.2f})"
        print(
            f"  {offer.flight_id} ({offer.source.kind}): arrives {offer.outbound[-1].arrival_at.isoformat()} | "
            f"{lines} | total: {total_label}"
        )
    print("\nShortlisted hotels:")
    for hotel in result.hotels:
        complete, subtotal = offer_cost_summary(hotel.price_lines)
        total_label = f"€{subtotal / 100:.2f}" if complete else f"incomplete (known €{subtotal / 100:.2f})"
        print(
            f"  {hotel.hotel_id} ({hotel.hotel_area}, cap {hotel.capacity}): "
            f"cutoff {hotel.latest_check_in_at.isoformat()} | total: {total_label}"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["fixture", "chat", "search-demo"], default="fixture")
    parser.add_argument("--integrated", action="store_true",
                        help="Use real Search and Local code with offline flight and weather fixtures")
    parser.add_argument("--store", choices=["memory", "postgres"], default="memory")
    parser.add_argument("--search-provider", choices=["fixture", "duffel"], default="fixture")
    parser.add_argument("--user", default="demo-user", help="Local demo identity")
    args = parser.parse_args()
    load_dotenv()
    configure_tracing()

    if args.mode == "search-demo":
        try:
            run_search_demo(args.search_provider)
        except (ValidationError, ValueError, RuntimeError) as error:
            raise SystemExit(str(error)) from None
        return

    if args.store == "postgres":
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            parser.error("--store postgres requires DATABASE_URL")
        preferences = PostgresPreferences(database_url)
    else:
        preferences = MemoryPreferences()
    if args.integrated:
        from app.local_demo import DESTINATIONS, integrated_graph
        from app.local_validation import team_validator
        if args.search_provider != "fixture":
            parser.error("--integrated requires fixture flights")
        validator = team_validator()
        print("Validator:", "team" if validator else "offline cross-check")
        destinations = DESTINATIONS
        flow = integrated_graph(validator=validator).invoke
    else:
        destinations = fixtures.DESTINATIONS
        flow = build_workflow(fixtures.search, fixtures.local, fixtures.validate).invoke
    coordinator = Coordinator(SessionStore(), preferences, destinations, fixtures.ORIGINS)

    try:
        if args.mode == "fixture":
            run_demo(coordinator, flow, args.user)
        else:
            settings = [
                os.getenv(name, "").strip()
                for name in ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME")
            ]
            if not all(settings):
                parser.error("--mode chat requires MODEL_BASE_URL, MODEL_API_KEY, and MODEL_NAME")
            base_url, key, model_name = settings
            with httpx.Client() as http:
                client = ModelClient(
                    http, base_url=base_url, api_key=key, model=model_name,
                    json_mode=os.getenv("MODEL_JSON_MODE", "1") != "0",
                )
                if args.integrated:
                    flow = integrated_graph(client, validator).invoke
                run_chat(TravelAssistant(coordinator, ModelIntake(client), flow), args.user)
    except psycopg.Error as error:
        raise SystemExit(f"Database operation failed ({type(error).__name__}). Check setup.") from None
    except (ValidationError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
