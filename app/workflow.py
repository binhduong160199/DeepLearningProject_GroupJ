"""LangGraph routing. Team adapters receive validated handoffs."""

from collections.abc import Callable
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.contracts import Handoff, LocalPlan, Repair, SearchResult, TripRequest, ValidationResult
from app.telemetry import observe

Search = Callable[[TripRequest, Repair | None], SearchResult]
Logistics = Callable[[TripRequest, SearchResult], tuple[LocalPlan, ...]]
Validate = Callable[[TripRequest, SearchResult, tuple[LocalPlan, ...]], ValidationResult]

MAX_OFFERS_PER_TYPE = 3
MAX_CANDIDATES = 9
MAX_REPAIRS = 1


class WorkflowState(TypedDict, total=False):
    request: TripRequest
    deadline: float
    search: SearchResult
    plans: tuple[LocalPlan, ...]
    result: ValidationResult
    attempts: tuple[ValidationResult, ...]
    repairs: int
    repair_hint: Repair


def check_deadline(state: WorkflowState):
    deadline = state.get("deadline")
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("The trip request timed out.")


def check_handoff(request: TripRequest, output: Handoff):
    if (request.request_id, request.revision) != (output.request_id, output.revision):
        raise ValueError("A stage returned a handoff for a different trip revision.")


def build_workflow(search: Search, local: Logistics, validate: Validate):
    def run_search(state: WorkflowState):
        with observe("agent.search"):
            check_deadline(state)
            result = search(state["request"], state.get("repair_hint"))
            check_deadline(state)
            check_handoff(state["request"], result)
            if max(len(result.flights), len(result.hotels)) > MAX_OFFERS_PER_TYPE:
                raise ValueError("Search returned more than three offers per type.")
            return {"search": result}

    def run_local(state: WorkflowState):
        with observe("agent.local"):
            check_deadline(state)
            plans = local(state["request"], state["search"])
            check_deadline(state)
            if len(plans) > MAX_CANDIDATES:
                raise ValueError("Local Logistics returned more than nine candidates.")
            for plan in plans:
                check_handoff(state["request"], plan)
            return {"plans": plans}

    def run_validation(state: WorkflowState):
        with observe("agent.validator"):
            check_deadline(state)
            result = validate(state["request"], state["search"], state["plans"])
            check_deadline(state)
            check_handoff(state["request"], result)
            return {"result": result, "attempts": (*state.get("attempts", ()), result)}

    def after_validation(state: WorkflowState):
        result = state["result"]
        return "repair" if (
            result.recommended is None and result.repair_hint
            and state.get("repairs", 0) < MAX_REPAIRS
        ) else END

    def prepare_repair(state: WorkflowState):
        with observe("workflow.repair") as span:
            check_deadline(state)
            hint = state["result"].repair_hint
            span.set_attribute("travel.workflow.repair_hint", hint)
            return {"repairs": state.get("repairs", 0) + 1, "repair_hint": hint}

    return (
        StateGraph(WorkflowState)
        .add_node("search", run_search)
        .add_node("local", run_local)
        .add_node("validate", run_validation)
        .add_node("repair", prepare_repair)
        .add_edge(START, "search")
        .add_edge("search", "local")
        .add_edge("local", "validate")
        .add_conditional_edges("validate", after_validation, ["repair", END])
        .add_edge("repair", "search")
        .compile()
    )
