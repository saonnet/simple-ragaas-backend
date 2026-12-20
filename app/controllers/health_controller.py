"""HTTP controller for health check endpoints."""

from fastapi import APIRouter

from app.schemas.common import HealthResponse
from app.services import health_service

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    return await health_service.get_health()
