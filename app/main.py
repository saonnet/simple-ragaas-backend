"""FastAPI application factory and composition root."""

from fastapi import FastAPI

from app.core.config import settings
from app.controllers.router import api_router, root_router


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
    )
    application.include_router(root_router)
    application.include_router(api_router)
    return application


app = create_app()
