"""Uvicorn entry point: uvicorn app.main:app --host 0.0.0.0 --port 8080."""

from .application import create_app

app = create_app()
