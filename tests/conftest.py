import os
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from sqlalchemy.engine import make_url

from app.app import create_app
from app.extensions import db


@pytest.fixture(scope="session")
def database_url():
    value = os.getenv("TEST_DATABASE_URL")
    if not value:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    url = make_url(value)
    if url.drivername != "postgresql+psycopg" or not (url.database or "").endswith("_test"):
        pytest.fail("Use a disposable postgresql+psycopg database with a name ending in _test.")
    with pytest.MonkeyPatch.context() as env:
        env.delenv("POSTGRES_HOST", raising=False)
        env.setenv("DATABASE_URL", value)
        env.setenv("TEST_USER_ID", str(uuid4()))
        env.setenv("TEST_USER_ROLE", "intern")
        env.delenv("WEB_DIST", raising=False)
        application = create_app()
        with application.app_context():
            try:
                upgrade()
            finally:
                db.engine.dispose()
                application.extensions["answer_executor"].shutdown()
    return value
