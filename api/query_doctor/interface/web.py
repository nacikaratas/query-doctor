from __future__ import annotations

from fastapi import FastAPI

from ..composition import build_doctor
from ..config import Settings
from .api import create_app


def app_factory() -> FastAPI:
    """uvicorn --factory entry point."""
    settings = Settings()
    return create_app(build_doctor(settings), [o.strip() for o in settings.cors_origins.split(",")])
