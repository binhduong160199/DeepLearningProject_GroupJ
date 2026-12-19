"""OpenTelemetry exporter setup for local runs and Langfuse OTLP/HTTP ingestion."""

from __future__ import annotations

import base64
import os
from collections.abc import Mapping

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanProcessor


def create_tracer_provider(
    *,
    exporter: SpanExporter | None = None,
    processor: SpanProcessor | None = None,
    service_name: str = "groupj-travel",
) -> TracerProvider:
    """Create a provider for injection in tests or for application bootstrap."""
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if processor is not None:
        provider.add_span_processor(processor)
    elif exporter is not None:
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(BatchSpanProcessor(exporter))
    return provider


def _langfuse_endpoint(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/api/public/otel/v1/traces"


def configure_tracing(
    environ: Mapping[str, str] | None = None,
    *,
    service_name: str = "groupj-travel",
) -> TracerProvider | None:
    """Configure an OTLP/HTTP exporter when endpoint and authentication are available."""
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    env = os.environ if environ is None else environ
    endpoint = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    headers = env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or env.get(
        "OTEL_EXPORTER_OTLP_HEADERS", ""
    )
    if not endpoint:
        base_endpoint = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if base_endpoint:
            endpoint = f"{base_endpoint.rstrip('/')}/v1/traces"
    if not endpoint:
        public_key = env.get("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = env.get("LANGFUSE_SECRET_KEY", "").strip()
        if public_key or secret_key:
            if not public_key or not secret_key:
                raise ValueError("Both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are required.")
            base_url = env.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
            endpoint = _langfuse_endpoint(base_url)
            encoded = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
            headers = f"Authorization=Basic {encoded},x-langfuse-ingestion-version=4"
    if not endpoint:
        return None

    parsed_headers = _parse_headers(headers)
    exporter = OTLPSpanExporter(endpoint=endpoint, headers=parsed_headers)
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider


def _parse_headers(header_text: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for pair in header_text.split(","):
        if not pair.strip():
            continue
        key, separator, value = pair.partition("=")
        if not separator or not key.strip():
            raise ValueError("OTEL exporter headers must use comma-separated key=value pairs.")
        headers[key.strip()] = value.strip()
    return headers
