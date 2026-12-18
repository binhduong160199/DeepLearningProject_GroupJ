"""Validator Agent entry point for the workflow."""

from app.contracts import LocalPlan, SearchResult, TripRequest, ValidationResult
from app.tools.validate_itinerary import validate_itinerary


def validate(
    request: TripRequest,
    search_result: SearchResult,
    plans: tuple[LocalPlan, ...],
) -> ValidationResult:
    """Return a structured, evidence-backed verdict for each local plan."""
    return validate_itinerary(request, search_result, plans)
