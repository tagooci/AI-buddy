from flask import Flask

from app import models  # noqa: F401 -- register models in SQLAlchemy metadata
from app.config import get_config
from app.extensions import db, migrate
from app.routes import api


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(get_config())
    db.init_app(app)
    migrate.init_app(app, db)
    app.register_blueprint(api)
    return app
