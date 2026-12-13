"""Member 2 + 3 LangGraph demo with the team's sample validator."""
import argparse
from contextlib import nullcontext
from functools import partial
import os
from uuid import uuid4

import httpx
from dotenv import load_dotenv

from app import fixtures
from app.agents.local import local
from app.agents.search import run_search
from app.contracts import TripRequest
from app.model_client import ModelClient
from app.providers.fixture_flights import FixtureFlightProvider
from app.workflow import build_workflow


def demo(client=None):
    request = TripRequest.model_validate(fixtures.DEMO_REQUEST | {
        "request_id": uuid4(), "revision": 1, "dietary_preferences": ("vegetarian",)
    })
    graph = build_workflow(
        partial(run_search, flight_provider=FixtureFlightProvider()),
        partial(local, client=client),
        fixtures.validate,
    )
    return graph.invoke({"request": request})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-model", action="store_true")
    args = parser.parse_args()
    client = None
    with (httpx.Client() if args.live_model else nullcontext()) as http:
        if args.live_model:
            load_dotenv()
            keys = ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME")
            if not all(os.getenv(k) for k in keys):
                parser.error("Configure " + ", ".join(keys))
            client = ModelClient(
                http, base_url=os.environ["MODEL_BASE_URL"], api_key=os.environ["MODEL_API_KEY"],
                model=os.environ["MODEL_NAME"], json_mode=os.getenv("MODEL_JSON_MODE", "1") != "0",
            )
        state = demo(client)
    print("Fixture travel data and sample validator. Model requested:", bool(client))
    for plan in state["plans"]:
        print(plan.flight_id, plan.hotel_id, plan.activities, plan.dining_options, plan.reason_codes)
