import os


def get_config() -> dict[str, str | int]:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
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

    return {
        "AGENT_HISTORY_LIMIT": history_limit,
        "PROCESSING_TIMEOUT_SECONDS": processing_timeout,
        "MAX_CONTENT_LENGTH": 64 * 1024,
        "TEST_USER_ID": os.getenv("TEST_USER_ID") or "00000000-0000-4000-8000-000000000001",
        "DATABASE_URL": database_url,
        "SQLALCHEMY_DATABASE_URI": database_url,
    }
