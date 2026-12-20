"""Measure full terminal-chat workflows with a real model and fixture travel data."""

import argparse
import json
import os
from statistics import median

import httpx
from dotenv import load_dotenv
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.agents.validator import validate
from app.local_demo import DEMO_TRIPS, DESTINATIONS, integrated_graph
from app.memory.preferences import MemoryPreferences
from app.memory.sessions import SessionStore
from app.model_client import ModelClient, ModelError
from app.observability import configure_tracing, create_tracer_provider
from app.service import TravelAssistant

CASES = (
    ("lisbon", ("B", "H1"), 68000),
    ("madrid", ("MB", "M1"), 67200),
    ("paris", ("CDG-F1", "CDG-H1"), 66700),
    ("rome", ("FCO-F1", "FCO-H1"), 66200),
    ("barcelona", ("BCN-F1", "BCN-H1"), 61100),
    ("amsterdam", ("AMS-F1", "AMS-H1"), 67000),
    ("berlin", ("BER-F1", "BER-H1"), 60200),
    ("vienna", ("VIE-F1", "VIE-H1"), 65100),
    ("athens", ("ATH-F1", "ATH-H1"), 66000),
)
MODEL_STEPS = {"model.coordinator.intake", "model.search", "model.local.rank"}
AGENT_STEPS = {"agent.coordinator", "agent.search", "agent.local", "agent.validator"}


def measure(assistant, exporter, case, session_id):
    city_id, expected_pair, expected_total = case
    scenario = DEMO_TRIPS[city_id]
    city, start, end = scenario["city"], scenario["outbound"], scenario["returning"]
    prompt = (
        f"Plan a trip for two adults from LHR to {city} from {start} to {end}. "
        "Our budget is 750 EUR and each person needs one carry-on."
    )
    exporter.clear()
    error = None
    try:
        reply = assistant.handle_turn("live-benchmark", session_id, prompt)
    except (ModelError, TimeoutError) as failure:
        error = str(failure)
        reply = None
    spans = exporter.get_finished_spans()
    trace_names = {span.name for span in spans}
    result = reply.itinerary if reply else None
    pair = result.recommended if result else None
    total = None
    if result and pair:
        total = next(v.total_minor for v in result.verdicts if (v.flight_id, v.hotel_id) == pair)
    model_spans = [span for span in spans if span.name in MODEL_STEPS]
    inputs = [span.attributes.get("gen_ai.usage.input_tokens") for span in model_spans]
    outputs = [span.attributes.get("gen_ai.usage.output_tokens") for span in model_spans]
    root = next(span for span in spans if span.name == "trip.request")
    ranking = reply.local_plan.ranking_status if reply and reply.local_plan else None

    return {
        "city": city,
        "success": (
            pair == expected_pair and total == expected_total and ranking == "ranked"
            and (MODEL_STEPS | AGENT_STEPS) <= trace_names
            and None not in inputs and None not in outputs
        ),
        "recommended": pair,
        "total_minor": total,
        "ranking": ranking,
        "latency_ms": round(root.attributes["travel.span.duration_ms"], 2),
        "model_calls": len(model_spans),
        "input_tokens": sum(inputs) if inputs and None not in inputs else None,
        "output_tokens": sum(outputs) if outputs and None not in outputs else None,
        "error": error or (reply.message if reply and result is None else None),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=3, help="Measure each city this many times.")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive.")
    load_dotenv()
    base_url, key, model = (os.getenv(k, "").strip() for k in (
        "MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME",
    ))
    if not all((base_url, key, model)):
        parser.error("Configure MODEL_BASE_URL, MODEL_API_KEY, and MODEL_NAME.")
    exporter = InMemorySpanExporter()
    processor = SimpleSpanProcessor(exporter)
    provider = configure_tracing()
    if provider is None:
        provider = create_tracer_provider(processor=processor)
        trace.set_tracer_provider(provider)
    else:
        provider.add_span_processor(processor)

    with httpx.Client() as http:
        client = ModelClient(
            http, base_url=base_url, api_key=key, model=model,
            json_mode=os.getenv("MODEL_JSON_MODE", "1") != "0",
        )
        coordinator = Coordinator(
            SessionStore(), MemoryPreferences(), DESTINATIONS, fixtures.ORIGINS,
        )
        assistant = TravelAssistant(
            coordinator, ModelIntake(client), integrated_graph(client, validator=validate).invoke,
            request_timeout=float(os.getenv("BENCHMARK_TIMEOUT_SECONDS", "45")),
        )
        rows = [
            measure(assistant, exporter, case, f"{repetition}-{case[0]}")
            for repetition in range(args.repetitions) for case in CASES
        ]
    print(json.dumps({
        "model": model,
        "travel_data": "fixture",
        "runs": len(rows),
        "successful": sum(row["success"] for row in rows),
        "latency_median_ms": median(row["latency_ms"] for row in rows),
        "results": rows,
    }, indent=2))
    if not all(row["success"] for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
