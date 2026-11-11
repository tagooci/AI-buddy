from uuid import UUID

from flask import Flask, g


def init_auth(app: Flask) -> None:
    """Use a fixed test profile until corporate authentication is connected."""
    try:
        user_id = UUID(app.config["TEST_USER_ID"])
    except (ValueError, TypeError, AttributeError) as error:
        raise RuntimeError("TEST_USER_ID must be a valid UUID.") from error

    @app.before_request
    def load_test_user() -> None:
        g.user_id = user_id
