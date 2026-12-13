"""Apply the initial Postgres schema to the configured development database."""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv


def migrate(database_url: str):
    sql = Path(__file__).resolve().parents[1] / "migrations" / "001_preferences.sql"
    with psycopg.connect(database_url, connect_timeout=5) as conn:
        conn.execute(sql.read_text(encoding="utf-8"))


def main():
    load_dotenv()
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise SystemExit("Set DATABASE_URL before applying the migration.")
    try:
        migrate(database_url)
    except psycopg.Error as error:
        raise SystemExit(f"Migration failed ({type(error).__name__}). Check database setup.") from None
    print("Preference schema is ready.")


if __name__ == "__main__":
    main()
