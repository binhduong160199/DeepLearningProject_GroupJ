"""Member 1 application entry points for the CLI and later frontends."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

import psycopg
from pydantic import ValidationError

from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.contracts import LocalPlan, PreferenceProfile, TripRequest, ValidationResult
from app.memory.sessions import StaleSession
from app.telemetry import observe
from app.workflow import WorkflowState


@dataclass(frozen=True)
class TurnResult:
    message: str
    itinerary: ValidationResult | None = None
    preference_saved: bool = False
    local_plan: LocalPlan | None = None
    trip: TripRequest | None = None
    repairs: int = 0
    trace_id: str | None = None


Workflow = Callable[[WorkflowState], WorkflowState]


class TravelAssistant:
    def __init__(
        self, coordinator: Coordinator, intake: ModelIntake, workflow: Workflow,
        *, request_timeout: float = 45,
    ):
        if request_timeout <= 0:
            raise ValueError("The request timeout must be positive.")
        self.coordinator = coordinator
        self.intake = intake
        self.workflow = workflow
        self.request_timeout = request_timeout

    def plan_trip(self, request: TripRequest) -> ValidationResult:
        """Run the graph from an already validated request."""
        with observe("trip.request"):
            return self.workflow(
                {"request": request, "deadline": monotonic() + self.request_timeout}
            )["result"]

    def handle_turn(self, user_id: str, session_id: str, message: str) -> TurnResult:
        message = message.strip()
        if not message or len(message) > 2000:
            return TurnResult("Enter a message between 1 and 2000 characters.")

        deadline = monotonic() + self.request_timeout
        remember = message == "/remember" or message.startswith("/remember ")
        instruction = message[len("/remember"):].strip() if remember else message
        if not instruction:
            return TurnResult("Use /remember followed by the preference you want to save.")

        sessions = self.coordinator.sessions
        store = self.coordinator.preferences
        with observe("trip.request") as span:
            session = sessions.get(user_id, session_id)
            memory_warning = ""
            try:
                with observe("tool.load_preferences"):
                    profile = store.load(user_id)
            except psycopg.Error:
                profile = PreferenceProfile()
                memory_warning = " Saved preferences are temporarily unavailable."

            with observe("agent.coordinator"):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("The trip request timed out.")
                decision = self.intake.interpret(
                    instruction, session, profile, self.coordinator.destinations,
                    origins=self.coordinator.origins, remember=remember, timeout=min(remaining, float(os.getenv("COORDINATOR_TIMEOUT_SECONDS", "15"))),
                )

                if monotonic() >= deadline:
                    raise TimeoutError("The trip request timed out.")
                if remember:
                    fields = decision.patch.model_dump(exclude_unset=True)
                    if decision.clarification:
                        reply = decision.clarification
                    elif not fields or set(fields) - PreferenceProfile.model_fields.keys():
                        reply = "Specify a baggage, hotel, dietary, or transport preference to save."
                    else:
                        try:
                            with observe("tool.save_preferences"):
                                store.save(user_id, PreferenceProfile.model_validate(fields))
                        except psycopg.Error:
                            reply = "The preference store is temporarily unavailable. Try saving again."
                        else:
                            sessions.update(user_id, session_id, lambda s: s.append_turn(
                                message, "Preference saved."
                            ))
                            return TurnResult("Preference saved.", preference_saved=True)
                    sessions.update(user_id, session_id, lambda s: s.append_turn(message, reply),
                                    expected=session)
                    return TurnResult(reply)

                try:
                    turn = self.coordinator.apply_turn(
                        user_id, session_id, decision.patch, message,
                        profile=profile, expected=session, clarification=decision.clarification,
                    )
                except ValidationError:
                    return TurnResult("The dates or trip details conflict. Please clarify the change.")
                except ValueError as error:
                    return TurnResult(str(error))
                if turn.request is None:
                    return TurnResult(turn.question + memory_warning)

            state = self.workflow({"request": turn.request, "deadline": deadline})
            result = state["result"]
            repairs = state.get("repairs", 0)
            span.set_attribute("travel.workflow.repairs", repairs)
            if result.recommended:
                reply = "A feasible itinerary has been verified; this is not a reservation."
            elif result.verdicts:
                reply = "The available candidates did not meet the trip requirements."
            else:
                reply = "The current data has no candidates for this trip."
            if not sessions.record_result(
                user_id, session_id, result, expected=turn.session, reply=reply
            ):
                raise StaleSession("The trip changed before planning finished. Please retry.")
            selected_plan = next(
                (plan for plan in state.get("plans", ())
                 if (plan.flight_id, plan.hotel_id) == result.recommended),
                None,
            )
            span_context = span.get_span_context()
            return TurnResult(
                reply + memory_warning, itinerary=result, local_plan=selected_plan,
                trip=turn.request, repairs=repairs,
                trace_id=f"{span_context.trace_id:032x}" if span_context.is_valid else None,
            )
