"""Aggregates all controller routers for registration in the application factory."""

from fastapi import APIRouter

from app.controllers import (
    health_controller,
    index_controller,
    ingest_controller,
    query_controller,
    users_controller,
)
from app.core.config import settings

root_router = APIRouter()
root_router.include_router(index_controller.router)
root_router.include_router(ingest_controller.router)
root_router.include_router(query_controller.router)

api_router = APIRouter(prefix=settings.api_prefix)
api_router.include_router(health_controller.router)
api_router.include_router(users_controller.router)
