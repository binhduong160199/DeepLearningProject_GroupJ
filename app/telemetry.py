"""Safe span defaults. Member 4 configures the OpenTelemetry provider/exporter."""

from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode


@contextmanager
def observe(name: str):
    tracer = trace.get_tracer("groupj.travel")
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception as error:
            span.set_attribute("error.type", type(error).__name__)
            span.set_status(Status(StatusCode.ERROR))
            raise
