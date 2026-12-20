"""Business logic for user registration, login, and token authentication."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    InvalidAccessTokenError,
    InvalidCredentialsError,
    UserAlreadyExistsError,
    UserNotFoundError,
)
from app.core.security import (
    create_access_token,
    hash_password,
    verify_access_token,
    verify_password,
)
from app.models.user import User
from app.schemas.auth import Token, UserCreate


async def register_user(db: AsyncSession, data: UserCreate) -> User:
    """Create a new user with a normalized email and hashed password."""
    email = data.email.strip().lower()

    existing = await db.scalar(
        select(User).where(func.lower(User.email) == email),
    )
    if existing is not None:
        raise UserAlreadyExistsError("User already exists")

    user = User(
        email=email,
        password_hash=hash_password(data.password),
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise UserAlreadyExistsError("User already exists") from exc
    await db.refresh(user)
    return user


async def login_user(
    db: AsyncSession,
    email: str,
    password: str,
) -> Token:
    """Verify credentials, record the login time, and issue an access token."""
    normalized_email = email.strip().lower()
    user = await db.scalar(
        select(User).where(func.lower(User.email) == normalized_email),
    )
    if user is None or not verify_password(password, user.password_hash):
        raise InvalidCredentialsError("Incorrect email or password")

    user.last_login = datetime.now(UTC)
    await db.commit()

    expires_in = timedelta(minutes=settings.access_token_expire_minutes)
    access_token = create_access_token(
        {"sub": str(user.id)},
        expires_in=expires_in,
    )
    return Token(access_token=access_token)


async def get_user_by_id(db: AsyncSession, user_id: int) -> User:
    """Return a user by primary key or raise if it does not exist."""
    user = await db.get(User, user_id)
    if user is None:
        raise UserNotFoundError("User does not exist")
    return user


async def list_users(db: AsyncSession) -> list[User]:
    """Return all users ordered by primary key."""
    result = await db.scalars(select(User).order_by(User.id))
    return list(result.all())


async def get_user_from_token(db: AsyncSession, token: str) -> User:
    """Resolve a bearer token to its active user."""
    subject = verify_access_token(token)
    if subject is None:
        raise InvalidAccessTokenError("Invalid or expired token")

    try:
        user_id = int(subject)
    except ValueError as exc:
        raise InvalidAccessTokenError("Invalid or expired token") from exc

    user = await db.get(User, user_id)
    if user is None:
        raise InvalidAccessTokenError("Invalid or expired token")
    return user
