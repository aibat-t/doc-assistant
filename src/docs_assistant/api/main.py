"""Точка входа HTTP API: /health, /health/ready, POST /ask."""

from fastapi import FastAPI

from docs_assistant import __version__
from docs_assistant.api.ask import router as ask_router
from docs_assistant.api.health import router as health_router


def create_app() -> FastAPI:
    app = FastAPI(title="Docs Assistant (RAG)", version=__version__)
    app.include_router(health_router)
    app.include_router(ask_router)
    return app


app = create_app()
