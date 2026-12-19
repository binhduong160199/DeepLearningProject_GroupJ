import json

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.memory.preferences import MemoryPreferences
from app.memory.sessions import SessionStore
from app.model_client import ModelClient
from app.observability import configure_tracing, create_tracer_provider
from app.service import TravelAssistant
from app.telemetry import observe
from app.workflow import build_workflow


def test_integrated_request_exports_agent_tree_safe_attributes_and_model_usage():
    exporter = InMemorySpanExporter()
    provider = create_tracer_provider(
        processor=SimpleSpanProcessor(exporter), service_name="test-travel"
    )
    trace.set_tracer_provider(provider)

    def search(request, repair_hint):
        with observe("model.search") as span:
            span.set_attribute("gen_ai.usage.input_tokens", 12)
            span.set_attribute("gen_ai.usage.output_tokens", 7)
        with observe("tool.search_flights") as span:
            span.set_attribute("travel.provider.mode", "fixture")
            span.set_attribute("travel.tool.outcome", "ok")
        return fixtures.search(request, repair_hint)

    def local(request, search_result):
        with observe("tool.find_airport_transfer") as span:
            span.set_attribute("travel.provider.mode", "fixture")
            span.set_attribute("travel.tool.outcome", "ok")
        with observe("tool.get_weather_forecast") as span:
            span.set_attribute("travel.provider.mode", "fixture")
            span.set_attribute("travel.tool.outcome", "unavailable")
        return fixtures.local(request, search_result)

    def provider_response(http_request):
        body = json.loads(http_request.content)
        assert body["messages"][0]["content"]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"patch": fixtures.DEMO_REQUEST})}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 4},
            },
        )

    coordinator = Coordinator(
        SessionStore(), MemoryPreferences(), fixtures.DESTINATIONS, fixtures.ORIGINS
    )
    workflow = build_workflow(search, local, fixtures.validate).invoke
    with httpx.Client(transport=httpx.MockTransport(provider_response)) as http:
        client = ModelClient(
            http, base_url="https://test.invalid/v1", api_key="test", model="test-model"
        )
        assistant = TravelAssistant(
            coordinator, ModelIntake(client), workflow
        )
        result = assistant.handle_turn("alice", "trip", "Plan the sample trip.")

    assert result.itinerary is not None
    assert result.itinerary.recommended == ("B", "H1")
    spans = exporter.get_finished_spans()
    by_name = {span.name: span for span in spans}
    request_span = by_name["trip.request"]
    for name in ("agent.coordinator", "agent.search", "agent.local", "agent.validator"):
        assert name in by_name
        assert by_name[name].attributes["travel.span.duration_ms"] >= 0
        assert by_name[name].parent.span_id == request_span.context.span_id
    assert by_name["agent.search"].context.trace_id == request_span.context.trace_id
    assert by_name["agent.local"].context.trace_id == request_span.context.trace_id
    assert by_name["agent.validator"].context.trace_id == request_span.context.trace_id
    assert by_name["model.coordinator.intake"].attributes["gen_ai.usage.input_tokens"] == 15
    assert by_name["model.coordinator.intake"].attributes["gen_ai.usage.output_tokens"] == 4
    assert (
        by_name["model.coordinator.intake"].parent.span_id
        == by_name["agent.coordinator"].context.span_id
    )
    assert by_name["model.search"].attributes["gen_ai.usage.input_tokens"] == 12
    assert by_name["model.search"].attributes["gen_ai.usage.output_tokens"] == 7
    assert by_name["tool.search_flights"].parent.span_id == by_name["agent.search"].context.span_id
    assert by_name["tool.find_airport_transfer"].parent.span_id == by_name["agent.local"].context.span_id
    assert "tool.search_flights" in by_name
    assert "tool.find_airport_transfer" in by_name
    assert all("prompt" not in str(span.attributes).lower() for span in spans)
    provider.shutdown()


def test_tracing_is_optional_without_endpoint_but_rejects_partial_langfuse_keys():
    assert configure_tracing(environ={}) is None
    with pytest.raises(ValueError, match="Both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY"):
        configure_tracing(environ={"LANGFUSE_PUBLIC_KEY": "public"})
