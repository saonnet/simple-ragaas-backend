"""Business logic for health checks."""

from app.core.config import settings
from app.schemas.common import HealthResponse


async def get_health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=settings.version,
    )
