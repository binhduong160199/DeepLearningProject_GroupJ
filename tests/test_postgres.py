import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from app.contracts import PreferenceProfile
from app.db import migrate
from app.memory.preferences import PostgresPreferences


def test_postgres_migration_persistence_and_independent_updates():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run against a disposable Postgres database.")
    migrate(url)
    migrate(url)
    first, second = map(str, (uuid4(), uuid4()))
    try:
        store = PostgresPreferences(url)
        with ThreadPoolExecutor(max_workers=2) as pool:
            dietary = pool.submit(
                store.save, first, PreferenceProfile(dietary_preferences=("vegetarian",))
            )
            baggage = pool.submit(store.save, first, PreferenceProfile(carry_on_per_person=1))
            dietary.result()
            baggage.result()
        reopened = PostgresPreferences(url)
        assert reopened.load(first).dietary_preferences == ("vegetarian",)
        assert reopened.load(first).carry_on_per_person == 1
        assert reopened.load(second) == PreferenceProfile()
        reopened.save(first, PreferenceProfile(dietary_preferences=None))
        assert store.load(first).dietary_preferences is None
        assert store.load(first).carry_on_per_person == 1
    finally:
        with psycopg.connect(url) as conn:
            conn.execute("DELETE FROM user_preferences WHERE user_id = %s", (first,))
