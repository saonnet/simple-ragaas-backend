"""ASGI entry point.

Keeps ``uvicorn main:app`` working while the application lives in ``app/``.
"""

from app.main import app

__all__ = ["app"]
