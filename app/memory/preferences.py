"""Persistent preference patches keyed by an application-supplied identity."""

from copy import deepcopy
from threading import Lock
from typing import Protocol

import psycopg
from psycopg.types.json import Jsonb

from app.contracts import PreferenceProfile


class PreferenceStore(Protocol):
    def load(self, user_id: str) -> PreferenceProfile: ...
    def save(self, user_id: str, changes: PreferenceProfile) -> PreferenceProfile: ...


class MemoryPreferences:
    """Same patch semantics as Postgres for the credential-free fixture."""

    def __init__(self):
        self._profiles: dict[str, PreferenceProfile] = {}
        self._lock = Lock()

    def load(self, user_id: str) -> PreferenceProfile:
        with self._lock:
            return deepcopy(self._profiles.get(user_id, PreferenceProfile()))

    def save(self, user_id: str, changes: PreferenceProfile) -> PreferenceProfile:
        with self._lock:
            current = self._profiles.get(user_id, PreferenceProfile())
            updated = PreferenceProfile.model_validate(
                current.model_dump() | changes.model_dump(exclude_unset=True)
            )
            self._profiles[user_id] = updated
            return deepcopy(updated)


class PostgresPreferences:
    def __init__(self, database_url: str):
        self._database_url = database_url

    def load(self, user_id: str) -> PreferenceProfile:
        with psycopg.connect(self._database_url, connect_timeout=5) as conn:
            row = conn.execute(
                "SELECT preferences FROM user_preferences WHERE user_id = %s",
                (user_id,),
            ).fetchone()
        return PreferenceProfile.model_validate(row[0]) if row else PreferenceProfile()

    def save(self, user_id: str, changes: PreferenceProfile) -> PreferenceProfile:
        patch = changes.model_dump(mode="json", exclude_unset=True)
        if not patch:
            return self.load(user_id)
        with psycopg.connect(self._database_url, connect_timeout=5) as conn:
            result = conn.execute(
                """
                INSERT INTO user_preferences (user_id, preferences)
                VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    preferences = user_preferences.preferences || EXCLUDED.preferences,
                    updated_at = now()
                RETURNING preferences
                """,
                (user_id, Jsonb(patch)),
            ).fetchone()
            return PreferenceProfile.model_validate(result[0])
