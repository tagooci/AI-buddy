import os
from datetime import date

from sqlalchemy.engine import URL


def get_config() -> dict[str, str | int | date | URL | None]:
    database_url = os.getenv("DATABASE_URL")
    postgres_host = os.getenv("POSTGRES_HOST")
    if not database_url and postgres_host:
        database_url = URL.create(
            "postgresql+psycopg",
            username=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            host=postgres_host,
            port=5432,
            database=os.environ["POSTGRES_DB"],
        )
    if database_url is None or database_url == "":
        raise RuntimeError("Set DATABASE_URL in the environment or .env before starting the app.")

    try:
        processing_timeout = int(os.getenv("PROCESSING_TIMEOUT_SECONDS") or "120")
        if processing_timeout <= 0:
            raise ValueError
    except ValueError as error:
        raise RuntimeError("PROCESSING_TIMEOUT_SECONDS must be a positive integer.") from error

    try:
        history_limit = int(os.getenv("AGENT_HISTORY_LIMIT") or "20")
        if history_limit <= 0:
            raise ValueError
    except ValueError as error:
        raise RuntimeError("AGENT_HISTORY_LIMIT must be a positive integer.") from error

    role = os.getenv("TEST_USER_ROLE") or "intern"
    if role not in {"intern", "mentor"}:
        raise RuntimeError("TEST_USER_ROLE must be intern or mentor.")
    try:
        adaptation_start = (
            date.fromisoformat(os.environ["ADAPTATION_START_DATE"])
            if os.getenv("ADAPTATION_START_DATE")
            else None
        )
    except ValueError as error:
        raise RuntimeError("ADAPTATION_START_DATE must be a date in YYYY-MM-DD format.") from error

    return {
        "TEST_USER_ROLE": role,
        "ADAPTATION_START_DATE": adaptation_start,
        "AGENT_HISTORY_LIMIT": history_limit,
        "PROCESSING_TIMEOUT_SECONDS": processing_timeout,
        "MAX_CONTENT_LENGTH": 64 * 1024,
        "TEST_USER_ID": os.getenv("TEST_USER_ID") or "00000000-0000-4000-8000-000000000001",
        "DATABASE_URL": database_url,
        "SQLALCHEMY_DATABASE_URI": database_url,
    }
