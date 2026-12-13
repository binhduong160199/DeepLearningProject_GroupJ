"""Run a repeatable fixture demo or open a model-backed terminal chat."""

import argparse
import os

import httpx
import psycopg
from dotenv import load_dotenv
from pydantic import ValidationError

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.contracts import PreferenceProfile, TripDraft
from app.memory.preferences import MemoryPreferences, PostgresPreferences
from app.memory.sessions import SessionStore, StaleSession
from app.model_client import ModelClient, ModelError
from app.service import TravelAssistant, Workflow
from app.telemetry import observe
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["fixture", "chat"], default="fixture")
    parser.add_argument("--store", choices=["memory", "postgres"], default="memory")
    parser.add_argument("--user", default="demo-user", help="Local demo identity")
    args = parser.parse_args()
    load_dotenv()

    if args.store == "postgres":
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            parser.error("--store postgres requires DATABASE_URL")
        preferences = PostgresPreferences(database_url)
    else:
        preferences = MemoryPreferences()
    coordinator = Coordinator(SessionStore(), preferences, fixtures.DESTINATIONS, fixtures.ORIGINS)
    flow = build_workflow(fixtures.search, fixtures.local, fixtures.validate).invoke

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
                run_chat(TravelAssistant(coordinator, ModelIntake(client), flow), args.user)
    except psycopg.Error as error:
        raise SystemExit(f"Database operation failed ({type(error).__name__}). Check setup.") from None
    except (ValidationError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
