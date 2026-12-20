"""Schemas shared across multiple controllers."""

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Health status of the service."""

    status: str = Field(
        examples=["ok"],
        description="Overall service health status.",
    )
    app_name: str = Field(description="Application name.")
    version: str = Field(description="Application version.")
