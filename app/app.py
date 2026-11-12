import os
from pathlib import Path

from flask import Flask, send_from_directory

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

    @app.get("/knowledge/<path:filename>")
    def knowledge_file(filename: str):
        data = Path(__file__).resolve().parent.parent / "data" / "playbook"
        return send_from_directory(data, filename, mimetype="text/plain")

    if web_dist := os.getenv("WEB_DIST"):
        dist = Path(web_dist).resolve()

        @app.get("/")
        def index():
            return send_from_directory(dist, "index.html", max_age=0)

        @app.get("/assets/<path:filename>")
        def frontend_asset(filename: str):
            return send_from_directory(dist / "assets", filename)

        for asset in dist.iterdir():
            if asset.is_file() and asset.name != "index.html":
                app.add_url_rule(
                    f"/{asset.name}",
                    endpoint=f"frontend:{asset.name}",
                    view_func=lambda filename=asset.name: send_from_directory(dist, filename),
                )
    return app
