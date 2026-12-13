"""Process-local conversation state with atomic updates and revision checks."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from threading import Lock
from uuid import UUID, uuid4

from app.contracts import TripDraft, ValidationResult


class StaleSession(RuntimeError):
    """The conversation changed while a turn was in progress."""


@dataclass(frozen=True)
class Session:
    request_id: UUID = field(default_factory=uuid4)
    draft: TripDraft = field(default_factory=TripDraft)
    revision: int = 0
    recent_turns: tuple[str, ...] = ()
    recent_replies: tuple[str, ...] = ()
    older_summary: str = ""
    result: ValidationResult | None = None

    def append_turn(self, message: str, reply: str = "") -> "Session":
        messages = (*self.recent_turns, message[:1000])
        replies = (*self.recent_replies, reply[:500])
        summary = self.older_summary
        if len(messages) > 6:
            # Keep short excerpts from older exchanges. Exact trip data remains in draft.
            excerpt = f"User: {messages[0][:120]} / Assistant: {replies[0][:100]}"
            summary = f"{summary}\n{excerpt}".strip()[-600:]
        return replace(
            self, recent_turns=messages[-6:], recent_replies=replies[-6:], older_summary=summary,
        )


class SessionStore:
    def __init__(self):
        self._sessions: dict[tuple[str, str], Session] = {}
        self._lock = Lock()

    def get(self, user_id: str, session_id: str) -> Session:
        with self._lock:
            key = (user_id, session_id)
            if key not in self._sessions:
                self._sessions[key] = Session()
            return self._sessions[key]

    def update(
        self, user_id: str, session_id: str, change: Callable[[Session], Session],
        *, expected: Session | None = None,
    ) -> Session:
        key = (user_id, session_id)
        with self._lock:
            current = self._sessions.get(key)
            if expected is not None and current is not expected:
                raise StaleSession("The trip changed while processing your message. Please retry.")
            updated = change(current if current is not None else Session())
            self._sessions[key] = updated
            return updated

    def record_result(
        self, user_id: str, session_id: str, result: ValidationResult,
        *, expected: Session | None = None, reply: str | None = None,
    ) -> bool:
        key = (user_id, session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None or (expected is not None and session is not expected):
                return False
            if (session.request_id, session.revision) != (result.request_id, result.revision):
                return False
            replies = session.recent_replies
            if reply is not None and replies:
                replies = (*replies[:-1], reply[:500])
            self._sessions[key] = replace(session, result=result, recent_replies=replies)
            return True
