"""Pydantic request and response schemas for users and authentication."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserCreate(BaseModel):
    """Registration payload for a new user."""

    email: EmailStr = Field(max_length=64)
    password: str = Field(min_length=8, max_length=200)


class UserPublic(BaseModel):
    """Publicly exposed user fields."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email_verified: bool
    created_at: datetime


class UserPrivate(UserPublic):
    """User fields visible only to the user themselves."""

    email: EmailStr = Field(max_length=64)
    last_login: datetime | None


class Token(BaseModel):
    """OAuth2 bearer access-token response."""

    access_token: str
    token_type: str = "bearer"
