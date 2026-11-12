"""Web entry point. Run database migrations before starting this application."""

from flask import Flask

from app.app import create_app as create_base_app
from app.checklist_seed import sync_intern_checklist
from app.team_seed import sync_team


def create_app() -> Flask:
    app = create_base_app()
    with app.app_context():
        sync_intern_checklist()
        sync_team()
    return app
