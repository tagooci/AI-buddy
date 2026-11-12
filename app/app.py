from flask import Flask

from app import models  # noqa: F401 -- register models in SQLAlchemy metadata
from app.auth import init_auth
from app.config import get_config
from app.errors import init_errors
from app.extensions import db, migrate
from app.routes import api
from app.services.execution import init_answer_executor
from app.team_seed import seed_team_command


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(get_config())
    init_errors(app)
    init_auth(app)
    db.init_app(app)
    migrate.init_app(app, db)
    init_answer_executor(app)
    app.register_blueprint(api)
    app.cli.add_command(seed_team_command)
    return app
