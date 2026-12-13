"""Validate structured intake and merge per-turn changes with session and profile."""

from dataclasses import dataclass, replace

from app.contracts import PreferenceProfile, TripDraft, TripRequest
from app.memory.preferences import PreferenceStore
from app.memory.sessions import Session, SessionStore

REQUIRED_QUESTIONS = {
    "origin_iata": "Which airport are you departing from?",
    "destination_iata": "Which airport are you flying to?",
    "destination_city_id": "Which city are you visiting?",
    "outbound_date": "What is the outbound date (YYYY-MM-DD)?",
    "return_date": "What is the return date (YYYY-MM-DD)?",
    "adults": "How many adults are traveling?",
    "max_total_minor": "What is the total EUR budget?",
}


@dataclass(frozen=True)
class IntakeResult:
    session: Session
    request: TripRequest | None = None
    question: str | None = None


class Coordinator:
    def __init__(
        self,
        sessions: SessionStore,
        preferences: PreferenceStore,
        destinations: dict[str, set[str]],
        origins: set[str] | None = None,
    ):
        self.sessions = sessions
        self.preferences = preferences
        self.destinations = destinations
        self.origins = origins

    def apply_turn(
        self,
        user_id: str,
        session_id: str,
        patch: TripDraft,
        turn_text: str = "",
        *,
        profile: PreferenceProfile | None = None,
        expected: Session | None = None,
        clarification: str | None = None,
    ) -> IntakeResult:
        if profile is None:
            profile = self.preferences.load(user_id)
        saved = profile.model_dump(exclude_none=True)
        changes = patch.model_dump(exclude_unset=True)

        def merge(current: Session) -> Session:
            values = saved | current.draft.model_dump(exclude_unset=True) | changes
            if (changes.get("destination_iata") and "destination_city_id" not in changes
                and changes["destination_iata"] != current.draft.destination_iata):
                cities = [
                    city for city, airports in self.destinations.items()
                    if changes["destination_iata"] in airports
                ]
                if not cities:
                    raise ValueError("The destination airport is outside the configured cities.")
                values["destination_city_id"] = cities[0] if len(cities) == 1 else None
            if (changes.get("destination_city_id") and "destination_iata" not in changes
                and changes["destination_city_id"] != current.draft.destination_city_id):
                airports = self.destinations.get(changes["destination_city_id"], set())
                values["destination_iata"] = next(iter(airports)) if len(airports) == 1 else None
            draft = TripDraft.model_validate(values)
            if self.origins and draft.origin_iata and draft.origin_iata not in self.origins:
                raise ValueError("The origin airport is outside the configured routes.")
            if draft.destination_city_id:
                airports = self.destinations.get(draft.destination_city_id)
                if airports is None:
                    raise ValueError("The destination is outside the configured cities.")
                if draft.destination_iata and draft.destination_iata not in airports:
                    raise ValueError("The destination airport does not match the city.")
            changed = draft.model_dump(exclude_unset=True) != current.draft.model_dump(
                exclude_unset=True
            )
            question = clarification or next(
                (text for field, text in REQUIRED_QUESTIONS.items() if getattr(draft, field) is None),
                "",
            )
            return replace(
                current,
                draft=draft,
                revision=current.revision + int(changed),
                result=None if changed else current.result,
            ).append_turn(turn_text, question)

        session = self.sessions.update(user_id, session_id, merge, expected=expected)
        if session.recent_replies[-1]:
            return IntakeResult(session=session, question=session.recent_replies[-1])

        request = TripRequest.model_validate(
            session.draft.model_dump(exclude_none=True)
            | {"request_id": session.request_id, "revision": session.revision}
        )
        return IntakeResult(session=session, request=request)
