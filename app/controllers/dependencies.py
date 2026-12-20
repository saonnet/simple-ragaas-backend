"""Reusable FastAPI dependencies for authentication."""

from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidAccessTokenError
from app.core.security import oauth2_scheme
from app.db.session import get_db
from app.models.user import User
from app.services import auth_service


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Resolve the authenticated user from the request's bearer token."""
    try:
        return await auth_service.get_user_from_token(db, token)
    except InvalidAccessTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
